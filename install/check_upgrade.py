"""Block incomplete controller upgrades before touching a running service."""
import ast
import re
import sys
from pathlib import Path


def api_paths(path):
    tree = ast.parse(path.read_text(encoding="utf8"))
    return {v.value for v in ast.walk(tree) if isinstance(v, ast.Constant)
            and isinstance(v.value, str) and v.value.startswith("/api/")}


def tabs(path):
    return set(re.findall(r'<button[^>]*\bdata-t="([^"]+)"', path.read_text(encoding="utf8")))


def check(old, staged, version):
    required = {"controller.py", "collector_dispatch.py", "learning.py", "performance.py",
                "site_map_ingest.py", "site_map_sender.py", "site_map_backup.py",
                "collector_key_wallet_T_v0_2.py", "key_wallet.py", "admin.html",
                "collector_defaults.json", "pico_registry.py"}
    field = {"auction_coverage.py", "bot_operations.py", "collector_control.py",
             "collector_mailbox.py", "dispatch_policy.py", "nas_transfer.py",
             "scoped_dispatch.py", "server_sync.py"}
    if version.startswith("CONTROL-0.7.") or any((old/f).exists() for f in field):
        required |= field
    required |= {"grok_direct.py", "grok_receiver.py"}
    missing = sorted(n for n in required if not (staged/n).is_file())
    if missing:
        raise SystemExit("Missing installation files: " + repr(missing))
    routes = set()
    for name in sorted(required):
        if name.endswith(".py"):
            paths = api_paths(staged/name)
            routes.update(paths)
            if (old/name).is_file():
                lost = api_paths(old/name) - paths
                if lost:
                    raise SystemExit("Missing API paths in " + name + ": " + repr(sorted(lost)))
    needed = {"/api/collector/pico/slots", "/api/collector/pico/bind",
              "/api/admin/pico/reserve", "/api/collector/connect",
              "/api/collector/key/claim", "/api/admin/performance/appraisal-downloads"}
    if needed - routes:
        raise SystemExit("Missing required routes: " + repr(needed-routes))
    ui = staged/"admin.html"
    if (old/"admin.html").is_file() and tabs(old/"admin.html") - tabs(ui):
        raise SystemExit("Missing admin tabs")
    if 'id="picoNumber"' not in ui.read_text(encoding="utf8"):
        raise SystemExit("Missing registration UI")
    if 'VERSION = "' + version + '"' not in (staged/"controller.py").read_text(encoding="utf8"):
        raise SystemExit("Installer/controller version mismatch")
    print("Checked", len(routes), "API paths and", len(tabs(ui)), "tabs")


if __name__ == "__main__":
    check(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
