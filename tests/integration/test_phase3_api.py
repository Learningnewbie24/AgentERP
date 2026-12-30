import os
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agent_erp.api.app import create_app
from agent_erp.database.models import Base, User


class Phase3APITests(unittest.TestCase):
    def setUp(self):
        os.environ["AGENTERP_API_KEY"] = "phase3-test-key"
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        TestSession = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.session = TestSession()
        self.user = User(id="user-1", username="requester", role="requester", active=True)
        self.session.add(self.user)
        self.session.commit()

        self.app = create_app(TestSession)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        self.session.close()

    def headers(self):
        return {
            "X-AgentERP-API-Key": "phase3-test-key",
            "X-AgentERP-User-ID": "user-1",
        }

    def test_health_and_authenticated_execution(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)

        response = self.client.post(
            "/api/executions",
            headers=self.headers(),
            json={
                "workflow_name": "fixed_purchase_draft",
                "workflow_version": "1.0.0",
                "requesting_user_id": "user-1",
                "input_payload": {"vendor_id": 10},
            },
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["state"], "QUEUED")

        created_id = body["id"]
        fetched = self.client.get(
            f"/api/executions/{created_id}",
            headers=self.headers(),
        )
        self.assertEqual(fetched.status_code, 200)
        events = self.client.get(
            f"/api/executions/{created_id}/events",
            headers=self.headers(),
        )
        self.assertEqual(events.status_code, 200)
        self.assertGreaterEqual(len(events.json()), 2)

    def test_missing_api_key_is_rejected(self):
        response = self.client.post(
            "/api/executions",
            json={
                "workflow_name": "fixed_purchase_draft",
                "workflow_version": "1.0.0",
                "requesting_user_id": "user-1",
                "input_payload": {},
            },
        )
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
