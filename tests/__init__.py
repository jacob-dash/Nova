"""The test suites. Importing this package keeps them off Nova's live data:
tool calls a test runs are counted in a scratch file, not data/tool_stats.db."""
import os
import tempfile

os.environ.setdefault("NOVA_TOOL_STATS_DB", os.path.join(tempfile.gettempdir(), f"nova-test-tool-stats-{os.getpid()}.db"))
