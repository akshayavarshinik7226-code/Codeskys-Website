"""extra_hosts: host-gateway aliases are dropped, everything else is still refused."""
import sys
import unittest

sys.path.insert(0, sys.argv.pop(1) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else ".")
from kova import multiservice as ms  # noqa: E402

RAG = """services:
  backend:
    build:
      context: .
      dockerfile: Dockerfile.backend
    container_name: rag-backend
    ports:
      - "8000:8000"
    environment:
      LLM_PROVIDER: ${LLM_PROVIDER:-ollama}
      OLLAMA_MODEL: ${OLLAMA_MODEL:-qwen2.5-coder:7b}
      OLLAMA_BASE_URL: ${OLLAMA_BASE_URL:-http://host.docker.internal:11434}
      OPENAI_API_KEY: ${OPENAI_API_KEY:-}
      OPENAI_MODEL: ${OPENAI_MODEL:-gpt-4o-mini}
      VECTOR_DB: ${VECTOR_DB:-chroma}
    volumes:
      - ./data:/app/data
      - ./chroma_db:/app/chroma_db
      - ./faiss_db:/app/faiss_db
      - ./models:/app/models
    extra_hosts:
      - "host.docker.internal:host-gateway"

  frontend:
    build:
      context: .
      dockerfile: Dockerfile.frontend
    container_name: rag-frontend
    ports:
      - "8501:8501"
    environment:
      BACKEND_URL: http://backend:8000
    depends_on:
      - backend
"""
FILES = {"docker-compose.yml", "Dockerfile.backend", "Dockerfile.frontend", "requirements.txt", "data/a.txt",
         "models/all-MiniLM-L6-v2/README.md", "backend/main.py", "frontend/app.py"}


def svc(extra):
    return {"services": {"app": {"build": ".", "ports": ["8080"], "extra_hosts": extra}}}


class ExtraHosts(unittest.TestCase):
    def test_rag_project_now_plans(self):
        plan = ms.plan(ms.parse(RAG), FILES)
        text = repr(plan)
        self.assertNotIn("extra_hosts", text.replace("extra_hosts host.docker.internal removed", ""))
        self.assertNotIn("host-gateway", text)
        note = [w for w in plan["warnings"] if "extra_hosts" in w]
        self.assertEqual(len(note), 1, plan["warnings"])
        self.assertIn("OLLAMA_BASE_URL", note[0])
        print("\nRAG plan services:", [(s["name"], s["kind"]) for s in plan["services"]], "port", plan.get("port"))
        print("RAG warnings:", plan["warnings"])

    def test_host_gateway_forms_dropped(self):
        for extra in (["host.docker.internal:host-gateway"], ["host.docker.internal=host-gateway"],
                      {"host.docker.internal": "host-gateway"}, ["ollama:host-gateway", "db.local:host-gateway"]):
            plan = ms.plan(svc(extra), {"Dockerfile"})
            self.assertTrue(any("extra_hosts" in w for w in plan["warnings"]), extra)

    def test_other_entries_still_refused(self):
        for extra in (["host.docker.internal:172.17.0.1"], ["metadata:169.254.169.254"], ["db:10.0.0.5"],
                      ["host.docker.internal:host-gateway", "coolify:10.0.1.5"], {"x": "127.0.0.1"},
                      ["bad entry"], [1], "host.docker.internal:host-gateway", ["a b:host-gateway"]):
            with self.assertRaises(ms.ComposePlanError, msg=repr(extra)) as cm:
                ms.plan(svc(extra), {"Dockerfile"})
            self.assertIn("access to the server", str(cm.exception))

    def test_other_unsafe_keys_unchanged(self):
        for key, val in (("privileged", True), ("network_mode", "host"), ("pid", "host"), ("cap_add", ["NET_ADMIN"])):
            with self.assertRaises(ms.ComposePlanError):
                ms.plan({"services": {"app": {"build": ".", key: val,
                                              "extra_hosts": ["host.docker.internal:host-gateway"]}}}, {"Dockerfile"})

    def test_docker_socket_still_refused(self):
        with self.assertRaises(ms.ComposePlanError):
            ms.plan({"services": {"app": {"build": ".", "extra_hosts": ["h:host-gateway"],
                                          "volumes": ["/var/run/docker.sock:/var/run/docker.sock"]}}}, {"Dockerfile"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
