"""The test suites. Importing this package keeps them off Nova's live data: every data folder a
test uses, Nova's own included, gets a throwaway PostgreSQL schema (app/db.py, dropped when the run
ends), so tool calls a test runs are not counted in her real statistics."""
import os

# app/plan_usage.py keeps its last answer in memory only, not in Nova's data/plan_usage.json.
os.environ.setdefault("NOVA_PLAN_USAGE_FILE", "")
# app/pcs.py keeps the other PCs' reports in memory only, not in Nova's data/pcs.json.
os.environ.setdefault("NOVA_PCS_FILE", "")
os.environ.setdefault("NOVA_PG_SCHEMA", f"nova_test_{os.getpid()}")
# The service registry (app/registry.py) reads the gateway's live sphere.config.json; the suites get an
# empty site list instead (tests/fixtures/sphere.config.json is the status page suite's), so they don't
# change when a site is added.
os.environ.setdefault("NOVA_SPHERE_CONFIG", os.path.join(os.path.dirname(__file__), "fixtures", "sphere.config.empty.json"))
# plugins/_uia.py reads the real desktop's controls (the name check on clicks, desktop_live's control
# list): in the suites it answers nothing, and tests that need controls give made-up ones.
os.environ.setdefault("NOVA_UIA_OFF", "1")
