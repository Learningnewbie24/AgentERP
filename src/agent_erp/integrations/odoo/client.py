"""Odoo JSON-2 transport, schema discovery, and validated record operations."""

from __future__ import annotations

import ast
import http.client
import json
import math
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

PAGE_SIZE = 500
MAX_DISCOVERY_ROWS = 100_000
MAX_TOOL_LIMIT = 50
MAX_TOOL_ROUNDS = 10
MAX_TOOL_CALLS = 12
MAX_FILTERS = 10
MAX_READ_IDS = 50
MAX_FIELDS_PER_READ = 50
MAX_SCHEMA_FIELDS = 100
MAX_WRITE_FIELDS = 30
MAX_WRITE_IDS = 10
MAX_MANY2MANY_IDS = 100
MAX_WRITE_VALUE_LENGTH = 10_000
_APPROVAL_LOCK = threading.Lock()

APP_MODULES: dict[str, tuple[str, ...]] = {
    "sales": ("sale", "sale_management", "sale_stock"),
    "invoicing": ("account", "account_payment", "account_followup"),
    "inventory": ("stock", "product", "mrp"),
    "project": ("project", "project_enterprise"),
    "expenses": ("hr_expense",),
    "recruitment": ("hr_recruitment",),
    "employees": ("hr", "hr_contract"),
    "attendance": ("hr_attendance",),
}

READ_METHODS = ("search_read", "read", "search_count", "fields_get")
WRITE_METHODS = ("create", "write")
BLOCKED_WRITE_MODELS = {
    "ir.access",
    "ir.config_parameter",
    "ir.model",
    "ir.model.access",
    "ir.model.fields",
    "ir.module.module",
    "ir.rule",
    "res.groups",
    "res.users",
}
BLOCKED_WRITE_FIELDS = {
    "state",
    "stage_id",
    "kanban_state",
    "payment_state",
    "invoice_status",
    "reconciled",
    "posted_before",
}
MODEL_PREFIXES: dict[str, tuple[str, ...]] = {
    "sales": ("sale.",),
    "invoicing": ("account.",),
    "inventory": ("stock.", "product.", "mrp."),
    "project": ("project.",),
    "expenses": ("hr.expense",),
    "recruitment": ("hr.applicant", "hr.job"),
    "attendance": ("hr.attendance",),
    "employees": ("hr.employee", "hr.department", "hr.contract"),
}
FILTER_OPERATORS = (
    "=",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "ilike",
    "not ilike",
    "like",
    "not like",
    "in",
    "not in",
)


class CliError(Exception):
    """An expected, user-actionable CLI failure."""


class OdooAPIError(CliError):
    """An error returned by or while connecting to Odoo."""


class OdooAuthenticationError(OdooAPIError):
    """The Odoo API rejected authentication."""


class OdooPermissionError(OdooAPIError):
    """The authenticated Odoo identity lacks the required access."""


class OdooValidationError(OdooAPIError):
    """Odoo rejected request values or business validation."""


class OdooRecordNotFoundError(OdooAPIError):
    """A requested ERP record could not be found or accessed."""


class OdooTransportError(OdooAPIError):
    """A network or HTTP transport failure prevented the ERP call."""


class OdooTimeoutError(OdooTransportError):
    """The ERP call exceeded its configured timeout."""


class OdooUnknownOutcomeError(OdooAPIError):
    """The outcome of an ERP call could not be determined."""


class OdooVerificationError(OdooUnknownOutcomeError):
    """Read-after-write verification failed to confirm the expected ERP state or values."""


class OdooClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        database: str | None = None,
        timeout: int = 30,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise CliError("ODOO_URL must be an http(s) URL, such as https://mycompany.odoo.com.")
        if parsed.username or parsed.password:
            raise CliError("Do not put credentials in ODOO_URL; use ODOO_API_KEY.")
        path = parsed.path.rstrip("/")
        if path.endswith("/json/2"):
            path = path[: -len("/json/2")]
        self.base_url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", "")).rstrip("/")
        self.api_key = api_key
        self.database = database
        self.timeout = timeout

    def call(self, model: str, method: str, payload: dict[str, Any]) -> Any:
        safe_read = method in READ_METHODS
        attempts = 2 if safe_read else 1
        last_error: Exception | None = None

        for attempt in range(attempts):
            url = f"{self.base_url}/json/2/{model}/{method}"
            headers = {
                "Authorization": f"bearer {self.api_key}",
                "Content-Type": "application/json",
                "User-Agent": "erp-agent-cli/0.2",
            }
            if self.database:
                headers["X-Odoo-Database"] = self.database
            request = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    body = response.read().decode("utf-8")
            except urllib.error.HTTPError as error:
                body = error.read(1_000_000).decode("utf-8", errors="replace")
                detail = _service_error_message(body)
                if error.code in (401, 403):
                    if error.code == 401:
                        raise OdooAuthenticationError("Odoo authentication failed.") from None
                    raise OdooPermissionError(f"Odoo denied permission: {detail}") from None
                if error.code == 404:
                    raise OdooRecordNotFoundError(f"Odoo record or endpoint was not found: {detail}") from None
                if error.code in (408, 504):
                    raise OdooTimeoutError(f"Odoo returned HTTP {error.code}: {detail}") from None
                if error.code >= 500 and attempt + 1 < attempts:
                    last_error = OdooTransportError(f"Odoo returned HTTP {error.code}: {detail}")
                    continue
                if error.code == 400:
                    raise OdooValidationError(f"Odoo rejected the request: {detail}") from None
                raise OdooTransportError(f"Odoo returned HTTP {error.code}: {detail}") from None
            except TimeoutError as error:
                if attempt + 1 < attempts:
                    last_error = OdooTimeoutError("Odoo request timed out.")
                    continue
                raise OdooTimeoutError("Odoo request timed out.") from error
            except (urllib.error.URLError, http.client.HTTPException, OSError) as error:
                if attempt + 1 < attempts:
                    last_error = OdooTransportError("Could not reach Odoo.")
                    continue
                if not safe_read:
                    reason = getattr(error, "reason", error)
                    if not isinstance(reason, ConnectionRefusedError):
                        raise OdooUnknownOutcomeError(
                            f"Connection dropped during Odoo write ({type(error).__name__}); outcome unknown."
                        ) from error
                raise OdooTransportError("Could not reach Odoo.") from error
            try:
                return json.loads(body)
            except json.JSONDecodeError:
                raise OdooUnknownOutcomeError("Odoo returned a response that was not valid JSON.") from None

        if last_error is not None:
            raise last_error


def _service_error_message(body: str) -> str:
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return body[:500] or "No error details were returned."
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        name = data.get("name")
        message = data.get("message")
        if name and message:
            return f"{name}: {message}"
        if message:
            return str(message)
    return "The service did not provide an error message."


def _fetch_all(
    client: OdooClient,
    model: str,
    fields: list[str],
    domain: list[Any] | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = client.call(
            model,
            "search_read",
            {
                "domain": domain or [],
                "fields": fields,
                "limit": PAGE_SIZE,
                "offset": offset,
            },
        )
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise OdooAPIError(f"Odoo returned malformed records while reading {model}.")
        rows.extend(page)
        if len(rows) > MAX_DISCOVERY_ROWS:
            raise OdooAPIError(
                f"Discovery exceeded {MAX_DISCOVERY_ROWS} rows for {model}; "
                "the catalog is incomplete. Narrow discovery only after deciding which "
                "models are in scope."
            )
        if len(page) < PAGE_SIZE:
            return rows
        offset += PAGE_SIZE


def _fields_get(client: OdooClient, model: str) -> dict[str, dict[str, Any]]:
    result = client.call(
        model,
        "fields_get",
        {
            "attributes": [
                "string",
                "help",
                "type",
                "relation",
                "readonly",
                "required",
                "store",
                "selection",
            ]
        },
    )
    if not isinstance(result, dict):
        raise OdooAPIError(f"Odoo returned malformed fields_get metadata for {model}.")
    return {name: metadata for name, metadata in result.items() if isinstance(name, str) and isinstance(metadata, dict)}


def _field_projection(client: OdooClient, model: str, desired: tuple[str, ...]) -> list[str]:
    available = _fields_get(client, model)
    return [name for name in desired if name in available]


def _module_names(value: Any) -> list[str]:
    if isinstance(value, str):
        return sorted({part.strip() for part in value.split(",") if part.strip()})
    if isinstance(value, list):
        return sorted({str(part).strip() for part in value if isinstance(part, (str, int)) and str(part).strip()})
    return []


def _category_for(modules: list[str], model: str) -> str:
    module_set = set(modules)
    for category, known_modules in APP_MODULES.items():
        if module_set.intersection(known_modules):
            return category
    for category, prefixes in MODEL_PREFIXES.items():
        if model.startswith(prefixes):
            return category
    if modules:
        return modules[0]
    return "other"


def discover_catalog(client: OdooClient) -> dict[str, Any]:
    """Catalog every model and field visible through Odoo's metadata API."""
    model_projection = _field_projection(
        client,
        "ir.model",
        ("model", "name", "modules", "state", "transient", "abstract", "info"),
    )
    if not {"model", "name"}.issubset(model_projection):
        raise OdooAPIError("Odoo metadata does not expose the required ir.model fields.")
    model_rows = _fetch_all(client, "ir.model", model_projection)

    field_projection = _field_projection(
        client,
        "ir.model.fields",
        (
            "model",
            "name",
            "field_description",
            "help",
            "ttype",
            "relation",
            "readonly",
            "required",
            "store",
            "selection",
            "groups",
            "modules",
        ),
    )
    if not {"model", "name"}.issubset(field_projection):
        raise OdooAPIError("Odoo metadata does not expose the required ir.model.fields fields.")

    models: dict[str, dict[str, Any]] = {}
    for row in model_rows:
        model_name = row.get("model")
        if not isinstance(model_name, str) or not model_name:
            continue
        modules = _module_names(row.get("modules"))
        models[model_name] = {
            "model": model_name,
            "label": row.get("name"),
            "modules": modules,
            "category": _category_for(modules, model_name),
            "state": row.get("state"),
            "transient": row.get("transient"),
            "abstract": row.get("abstract"),
            "info": row.get("info"),
            "fields": [],
            "read_methods": list(READ_METHODS),
            "write_methods": list(WRITE_METHODS),
        }

    model_names = sorted(models)
    for start in range(0, len(model_names), 100):
        batch = model_names[start : start + 100]
        fields = _fetch_all(
            client,
            "ir.model.fields",
            field_projection,
            [["model", "in", batch]],
        )
        for field in fields:
            model_name = field.get("model")
            if model_name in models:
                models[model_name]["fields"].append(field)

    categories: dict[str, list[str]] = {}
    module_index: dict[str, list[str]] = {}
    for model_name, model in models.items():
        model["fields"].sort(key=lambda field: str(field.get("name", "")))
        categories.setdefault(model["category"], []).append(model_name)
        for module in model["modules"]:
            module_index.setdefault(module, []).append(model_name)
    for category_models in categories.values():
        category_models.sort()
    for module_models in module_index.values():
        module_models.sort()

    return {
        "schema_version": 2,
        "discovery": {
            "model_count": len(models),
            "field_count": sum(len(model["fields"]) for model in models.values()),
            "metadata_source": ["ir.model", "ir.model.fields"],
            "coverage": "Models and fields visible to the connected Odoo API user.",
            "method_discovery": (
                "JSON-2 metadata does not enumerate every public Python method. "
                "read_methods lists the standard read-only ORM methods this CLI exposes."
            ),
        },
        "categories": categories,
        "modules": module_index,
        "models": models,
        "generated_tool_families": [
            "list_models",
            "describe_model",
            "search_records",
            "count_records",
            "read_records",
            "create_record",
            "update_records",
        ],
    }


def _model_entry(catalog: dict[str, Any], model: Any) -> dict[str, Any]:
    if not isinstance(model, str) or model not in catalog["models"]:
        raise CliError("The requested model was not found in the discovered Odoo catalog.")
    return catalog["models"][model]


def _fields_by_name(model: dict[str, Any]) -> dict[str, dict[str, Any]]:
    fields: dict[str, dict[str, Any]] = {}
    for field in model.get("fields", []):
        if not isinstance(field, dict):
            continue
        name = field.get("name")
        if isinstance(name, str):
            fields[name] = field
    return fields


def _schema_field_names(model: dict[str, Any]) -> list[str]:
    return [field["name"] for field in model["fields"] if isinstance(field.get("name"), str)]


def _safe_field_names(model: dict[str, Any]) -> set[str]:
    return {
        field["name"]
        for field in model["fields"]
        if isinstance(field.get("name"), str) and not field["name"].startswith("__") and field.get("ttype") != "binary"
    }


def _model_write_methods(model: dict[str, Any]) -> list[str]:
    model_name = model.get("model")
    if model_name in BLOCKED_WRITE_MODELS or model.get("abstract") or model.get("transient"):
        return []
    return list(WRITE_METHODS)


def list_models(
    catalog: dict[str, Any],
    query: str = "",
    category: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise CliError("Model list limit must be an integer from 1 to 500.")
    if not isinstance(query, str) or not isinstance(category, str):
        raise CliError("Model query and category must be strings.")
    query = query.strip().casefold()
    category = category.strip().casefold()
    result = []
    for model in catalog["models"].values():
        searchable = " ".join([model["model"], str(model.get("label") or ""), *model.get("modules", [])]).casefold()
        if query and query not in searchable:
            continue
        if category and category not in (
            str(model.get("category", "")).casefold(),
            *(str(module).casefold() for module in model.get("modules", [])),
        ):
            continue
        result.append(
            {
                "model": model["model"],
                "label": model.get("label"),
                "category": model.get("category"),
                "modules": model.get("modules", []),
                "field_count": len(model.get("fields", [])),
                "read_methods": model.get("read_methods", []),
                "write_methods": _model_write_methods(model),
            }
        )
        if len(result) >= limit:
            break
    return result


def describe_model(
    catalog: dict[str, Any],
    model_name: Any,
    query: str = "",
    offset: int = 0,
    limit: int = MAX_SCHEMA_FIELDS,
) -> dict[str, Any]:
    model = _model_entry(catalog, model_name)
    if not isinstance(query, str):
        raise CliError("Field query must be a string.")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise CliError("Field offset must be a non-negative integer.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise CliError("Field limit must be an integer from 1 to 500.")
    field_query = query.casefold().strip()
    fields = [
        field
        for field in model["fields"]
        if not field_query
        or field_query in str(field.get("name", "")).casefold()
        or field_query in str(field.get("field_description", "")).casefold()
    ]
    return {
        "model": model["model"],
        "label": model.get("label"),
        "category": model.get("category"),
        "modules": model.get("modules", []),
        "state": model.get("state"),
        "transient": model.get("transient"),
        "abstract": model.get("abstract"),
        "read_methods": model.get("read_methods", []),
        "write_methods": _model_write_methods(model),
        "fields": fields[offset : offset + limit],
        "field_count": len(fields),
        "offset": offset,
        "next_offset": offset + limit if offset + limit < len(fields) else None,
    }


def _validate_filter_value(value: Any, operator: str) -> Any:
    if isinstance(value, dict) or value is None:
        if operator in ("=", "!=") and value is None:
            return False
        raise CliError("Filter values must be strings, numbers, booleans, or simple lists.")
    if isinstance(value, list):
        if operator not in ("in", "not in") or not value or len(value) > 100:
            raise CliError("'in' filters require a non-empty list of at most 100 values.")
        if any(isinstance(item, (dict, list)) or item is None for item in value):
            raise CliError("Filter lists may contain only simple scalar values.")
        return value
    if isinstance(value, float) and not math.isfinite(value):
        raise CliError("Numeric filter values must be finite.")
    if isinstance(value, str) and len(value) > 500:
        raise CliError("Filter values must be 500 characters or fewer.")
    return value


def _validated_domain(
    model: dict[str, Any],
    filters: Any,
) -> list[list[Any]]:
    if not isinstance(filters, list) or not filters:
        raise CliError("At least one filter is required to avoid an unbounded model scan.")
    if len(filters) > MAX_FILTERS:
        raise CliError(f"At most {MAX_FILTERS} filters are allowed.")
    available_fields = _safe_field_names(model)
    domain: list[list[Any]] = []
    for item in filters:
        if not isinstance(item, dict) or set(item) != {"field", "operator", "value"}:
            raise CliError("Each filter must contain exactly field, operator, and value.")
        field = item["field"]
        operator = item["operator"]
        if not isinstance(field, str) or field not in available_fields:
            raise CliError(f"Field {field!r} is not available for this model.")
        if operator not in FILTER_OPERATORS:
            raise CliError(f"Operator {operator!r} is not supported.")
        value = _validate_filter_value(item["value"], operator)
        domain.append([field, operator, value])
    return domain


def search_records(
    client: OdooClient,
    catalog: dict[str, Any],
    model_name: Any,
    filters: Any,
    fields: Any = None,
    limit: int = 10,
    offset: int = 0,
) -> list[dict[str, Any]]:
    model = _model_entry(catalog, model_name)
    domain = _validated_domain(model, filters)
    available_fields = _safe_field_names(model)
    if fields is None:
        selected_fields = [
            field["name"]
            for field in model["fields"]
            if field.get("name") in available_fields and field.get("ttype") != "binary"
        ][:20]
    else:
        if not isinstance(fields, list) or not fields:
            raise CliError("Fields must be a non-empty list of discovered field names.")
        if len(fields) > MAX_FIELDS_PER_READ:
            raise CliError(f"At most {MAX_FIELDS_PER_READ} fields can be requested.")
        unavailable_fields = [field for field in fields if not isinstance(field, str) or field not in available_fields]
        if unavailable_fields:
            raise CliError(
                f"Fields {unavailable_fields!r} are not in the discovered schema for "
                f"{model['model']}; call describe_model and retry with discovered field names."
            )
        selected_fields = list(dict.fromkeys(fields))
    if not selected_fields:
        raise CliError("No readable fields were discovered for this model.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_TOOL_LIMIT:
        raise CliError(f"Record limit must be an integer from 1 to {MAX_TOOL_LIMIT}.")
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 100_000:
        raise CliError("Record offset must be an integer from 0 to 100000.")
    result = client.call(
        model["model"],
        "search_read",
        {
            "domain": domain,
            "fields": selected_fields,
            "limit": limit,
            "offset": offset,
        },
    )
    if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
        raise OdooAPIError(f"Odoo returned malformed search results for {model['model']}.")
    if len(result) > limit:
        raise OdooAPIError("Odoo returned more records than the requested limit.")
    return result


def read_records(
    client: OdooClient,
    catalog: dict[str, Any],
    model_name: Any,
    ids: Any,
    fields: Any = None,
) -> list[dict[str, Any]]:
    model = _model_entry(catalog, model_name)
    if not isinstance(ids, list) or not ids or len(ids) > MAX_READ_IDS:
        raise CliError(f"Record ids must be a non-empty list of at most {MAX_READ_IDS} integers.")
    if any(isinstance(record_id, bool) or not isinstance(record_id, int) or record_id <= 0 for record_id in ids):
        raise CliError("Record ids must be positive integers.")
    available_fields = _safe_field_names(model)
    if fields is None:
        selected_fields = ["display_name"] if "display_name" in available_fields else ["id"]
    else:
        if not isinstance(fields, list) or not fields or len(fields) > MAX_FIELDS_PER_READ:
            raise CliError(f"Specify 1 to {MAX_FIELDS_PER_READ} discovered fields.")
        unavailable_fields = [field for field in fields if not isinstance(field, str) or field not in available_fields]
        if unavailable_fields:
            raise CliError(
                f"Fields {unavailable_fields!r} are not in the discovered schema for "
                f"{model['model']}; call describe_model and retry with discovered field names."
            )
        selected_fields = list(dict.fromkeys(fields))
    result = client.call(
        model["model"],
        "read",
        {"ids": list(dict.fromkeys(ids)), "fields": selected_fields},
    )
    if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
        raise OdooAPIError(f"Odoo returned malformed read results for {model['model']}.")
    return result


def count_records(
    client: OdooClient,
    catalog: dict[str, Any],
    model_name: Any,
    filters: Any,
) -> int:
    model = _model_entry(catalog, model_name)
    result = client.call(
        model["model"],
        "search_count",
        {"domain": _validated_domain(model, filters)},
    )
    if isinstance(result, bool) or not isinstance(result, int) or result < 0:
        raise OdooAPIError(f"Odoo returned an invalid record count for {model['model']}.")
    return result


def _writable_model(catalog: dict[str, Any], model_name: Any) -> dict[str, Any]:
    model = _model_entry(catalog, model_name)
    if not _model_write_methods(model):
        raise CliError(f"Writes are disabled for protected, abstract, or transient model {model['model']}.")
    return model


def _writable_fields(model: dict[str, Any]) -> dict[str, dict[str, Any]]:
    allowed_types = {
        "boolean",
        "char",
        "date",
        "datetime",
        "float",
        "html",
        "integer",
        "many2many",
        "many2one",
        "monetary",
        "selection",
        "text",
    }
    return {
        field["name"]: field
        for field in model["fields"]
        if isinstance(field.get("name"), str)
        and field["name"] not in BLOCKED_WRITE_FIELDS
        and field["name"] in _safe_field_names(model)
        and field.get("readonly") is False
        and field.get("store") is True
        and field.get("ttype") in allowed_types
    }


def _selection_options(field: dict[str, Any]) -> list[tuple[Any, Any]]:
    selection = field.get("selection")
    if isinstance(selection, str):
        try:
            selection = ast.literal_eval(selection)
        except (SyntaxError, ValueError):
            raise CliError(f"Cannot safely validate choices for selection field {field.get('name')}.") from None
    if not isinstance(selection, (list, tuple)):
        raise CliError(f"Selection options for {field.get('name')} are not statically discoverable.")
    return [(option[0], option[1]) for option in selection if isinstance(option, (list, tuple)) and len(option) == 2]


def _relation_label(client: OdooClient, catalog: dict[str, Any], relation: Any, record_id: int) -> str:
    if not isinstance(relation, str):
        raise CliError("The related model for this field is missing from discovered metadata.")
    relation_model = _model_entry(catalog, relation)
    safe_fields = _safe_field_names(relation_model)
    label_field = "display_name" if "display_name" in safe_fields else "name"
    if label_field not in safe_fields:
        raise CliError(f"Cannot resolve a display label for related model {relation}.")
    result = client.call(
        relation,
        "read",
        {"ids": [record_id], "fields": [label_field]},
    )
    if (
        not isinstance(result, list)
        or len(result) != 1
        or not isinstance(result[0], dict)
        or result[0].get("id") != record_id
    ):
        raise OdooAPIError(f"Could not verify {relation} record ID {record_id}.")
    return str(result[0].get(label_field) or f"{relation} ID {record_id}")


def _resolve_many2one_reference(
    client: OdooClient,
    catalog: dict[str, Any],
    field: dict[str, Any],
    value: Any,
) -> tuple[int, str]:
    relation = field.get("relation")
    if not isinstance(relation, str):
        raise CliError(f"Related model metadata is missing for {field.get('name')}.")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value, _relation_label(client, catalog, relation, value)
    if not isinstance(value, str) or not value.strip():
        raise CliError(f"Field {field.get('name')} requires a related record name or positive ID.")

    reference = value.strip()
    id_match = re.search(r"\bID\s*:\s*(\d+)\s*\)?\s*$", reference, re.IGNORECASE)
    if id_match:
        record_id = int(id_match.group(1))
        return record_id, _relation_label(client, catalog, relation, record_id)

    relation_model = _model_entry(catalog, relation)
    safe_fields = _safe_field_names(relation_model)
    lookup_field = "name" if "name" in safe_fields else "display_name"
    if lookup_field not in safe_fields:
        raise CliError(f"Related model {relation} has no searchable name field.")
    candidates = client.call(
        relation,
        "search_read",
        {
            "domain": [[lookup_field, "ilike", reference]],
            "fields": [lookup_field],
            "limit": 10,
            "offset": 0,
        },
    )
    if not isinstance(candidates, list) or any(not isinstance(row, dict) for row in candidates):
        raise OdooAPIError(f"Odoo returned malformed relation search results for {relation}.")
    exact_matches = [
        row
        for row in candidates
        if isinstance(row.get(lookup_field), str)
        and row[lookup_field].strip().casefold() == reference.casefold()
        and isinstance(row.get("id"), int)
        and not isinstance(row.get("id"), bool)
        and row["id"] > 0
    ]
    if len(exact_matches) == 1:
        record_id = exact_matches[0]["id"]
        return record_id, str(exact_matches[0][lookup_field])
    matching_labels = [
        f"{row.get(lookup_field)!r} (ID: {row.get('id')})"
        for row in candidates
        if isinstance(row.get("id"), int) and not isinstance(row.get("id"), bool)
    ]
    if len(exact_matches) > 1:
        raise CliError(
            f"Related value {reference!r} matches multiple {relation} records: "
            f"{', '.join(matching_labels)}. Ask the user to choose one."
        )
    raise CliError(
        f"Could not resolve {reference!r} to an exact {relation} record. "
        f"Candidates: {', '.join(matching_labels) if matching_labels else 'none'}. "
        "Ask the user for an exact name or ID."
    )


def _normalize_write_values(
    client: OdooClient,
    catalog: dict[str, Any],
    model: dict[str, Any],
    values: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(values, dict) or not values:
        raise CliError("Write values must be a non-empty object of field names and values.")
    if len(values) > MAX_WRITE_FIELDS:
        raise CliError(f"At most {MAX_WRITE_FIELDS} fields may be written at once.")
    writable = _writable_fields(model)
    normalized: dict[str, Any] = {}
    preview: dict[str, Any] = {}
    for name, value in values.items():
        if not isinstance(name, str) or name not in writable:
            raise CliError(f"Field {name!r} is not writable according to the discovered metadata.")
        field = writable[name]
        field_type = field["ttype"]
        if isinstance(value, str) and len(value) > MAX_WRITE_VALUE_LENGTH:
            raise CliError(f"Value for {name} exceeds {MAX_WRITE_VALUE_LENGTH} characters.")
        if field_type in {"char", "date", "datetime", "html", "text"}:
            if value is not False and not isinstance(value, str):
                raise CliError(f"Field {name} requires text or false.")
            if field_type in {"date", "datetime"} and isinstance(value, str) and not value.strip():
                raise CliError(f"Field {name} requires a non-empty date/time value.")
        elif field_type == "selection":
            selected_key = next(
                (
                    key
                    for key, label in _selection_options(field)
                    if (type(value) is type(key) and value == key)
                    or (
                        isinstance(value, str)
                        and value.strip().casefold() in {str(key).casefold(), str(label).casefold()}
                    )
                ),
                None,
            )
            if selected_key is None:
                options = ", ".join(f"{key} ({label})" for key, label in _selection_options(field))
                raise CliError(f"Value for {name} must match one of the discovered options: {options}.")
            value = selected_key
        elif field_type == "boolean":
            if not isinstance(value, bool):
                raise CliError(f"Field {name} requires a boolean value.")
        elif field_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise CliError(f"Field {name} requires an integer value.")
        elif field_type in {"float", "monetary"}:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise CliError(f"Field {name} requires a finite numeric value.")
        elif field_type == "many2one":
            if (
                value is None
                or value is False
                or (
                    isinstance(value, str)
                    and (
                        value.strip().casefold() in {"", "none", "n/a", "null"}
                        or value.strip().casefold().startswith("not specified")
                    )
                )
            ):
                value = False
            else:
                value, label = _resolve_many2one_reference(
                    client,
                    catalog,
                    field,
                    value,
                )
                preview[name] = {"id": value, "display_name": label}
        elif field_type == "many2many":
            if (
                not isinstance(value, list)
                or len(value) > MAX_MANY2MANY_IDS
                or any(isinstance(item, bool) or not isinstance(item, int) or item <= 0 for item in value)
            ):
                raise CliError(f"Field {name} requires a list of up to {MAX_MANY2MANY_IDS} positive IDs.")
            value = [[6, 0, list(dict.fromkeys(value))]]
        normalized[name] = value
        preview.setdefault(name, value)
    return normalized, preview


def _request_write_approval(action: str, model: dict[str, Any], preview: dict[str, Any]) -> bool:
    with _APPROVAL_LOCK:
        print("\n" + "=" * 70)
        print(f"HUMAN APPROVAL REQUIRED - {action.upper()} {model['model']}")
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        try:
            answer = input("Execute this exact change? Type 'yes' to approve: ").strip().casefold()
        except EOFError:
            print("No approval input received; write canceled.")
            return False
        except KeyboardInterrupt:
            print("\nWrite canceled; Odoo was not changed.")
            return False
        if answer != "yes":
            print("Write canceled; Odoo was not changed.")
            return False
    return True


def create_record(
    client: OdooClient,
    catalog: dict[str, Any],
    model_name: Any,
    values: Any,
) -> dict[str, Any]:
    model = _writable_model(catalog, model_name)
    normalized_values, preview_values = _normalize_write_values(
        client,
        catalog,
        model,
        values,
    )
    if not _request_write_approval(
        "create",
        model,
        {
            "values": preview_values,
            "notice": "Odoo will apply defaults and server-side validation.",
        },
    ):
        return {"status": "cancelled", "model": model["model"]}
    result = client.call(
        model["model"],
        "create",
        {"vals_list": [normalized_values]},
    )
    if isinstance(result, bool):
        raise OdooAPIError(f"Odoo returned an invalid create result for {model['model']}.")
    if isinstance(result, int) and result > 0:
        record_ids = [result]
    elif (
        isinstance(result, list)
        and result
        and all(
            isinstance(record_id, int) and not isinstance(record_id, bool) and record_id > 0 for record_id in result
        )
    ):
        record_ids = result
    else:
        raise OdooAPIError(f"Odoo returned an unexpected create result for {model['model']}.")
    return {"status": "created", "model": model["model"], "ids": record_ids}


def update_records(
    client: OdooClient,
    catalog: dict[str, Any],
    model_name: Any,
    ids: Any,
    values: Any,
) -> dict[str, Any]:
    model = _writable_model(catalog, model_name)
    if (
        not isinstance(ids, list)
        or not ids
        or len(ids) > MAX_WRITE_IDS
        or any(isinstance(record_id, bool) or not isinstance(record_id, int) or record_id <= 0 for record_id in ids)
    ):
        raise CliError(f"Provide 1 to {MAX_WRITE_IDS} positive record IDs to update.")
    record_ids = list(dict.fromkeys(ids))
    normalized_values, preview_values = _normalize_write_values(
        client,
        catalog,
        model,
        values,
    )
    preview_fields = list(normalized_values)
    if "display_name" in _safe_field_names(model):
        preview_fields.insert(0, "display_name")
    current_records = client.call(
        model["model"],
        "read",
        {"ids": record_ids, "fields": list(dict.fromkeys(preview_fields))},
    )
    if not isinstance(current_records, list) or any(not isinstance(row, dict) for row in current_records):
        raise OdooAPIError(f"Odoo returned malformed records while preparing update of {model['model']}.")
    returned_ids = [row.get("id") for row in current_records]
    if any(isinstance(record_id, bool) or not isinstance(record_id, int) for record_id in returned_ids) or set(
        returned_ids
    ) != set(record_ids):
        raise CliError("Odoo did not return every requested record. Check record IDs and access; no update was made.")
    if not _request_write_approval(
        "update",
        model,
        {
            "records_before": current_records,
            "proposed_values": preview_values,
            "affected_ids": record_ids,
            "notice": "Odoo will apply server-side validation and permissions.",
        },
    ):
        return {"status": "cancelled", "model": model["model"], "ids": record_ids}
    result = client.call(
        model["model"],
        "write",
        {"ids": record_ids, "vals": normalized_values},
    )
    if result is not True:
        raise OdooAPIError(f"Odoo did not confirm the update to {model['model']}.")
    return {"status": "updated", "model": model["model"], "ids": record_ids}
