"""Write scratch\\watchdog-values.txt: the two values the watchdog script needs.

    venv\\Scripts\\python.exe tools\\make_watchdog_script.py

The Apps Script code (service\\watchdog.gs) holds no secrets; it reads them from its
Script Properties. This prints nothing secret: it writes the values to scratch\\ (never
saved in git) for you to copy into Project Settings > Script Properties. If config.toml
has no watchdog_secret yet, a random one is made and saved there first.
"""

import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bridge import config  # noqa: E402

CONFIG = ROOT / "config.toml"


def main() -> None:
    cfg = config.load(CONFIG)
    if not cfg.alerts.ntfy_topic:
        sys.exit("Fill in ntfy_topic in config.toml first.")
    secret = cfg.alerts.watchdog_secret
    if not secret:
        secret = secrets.token_urlsafe(24)
        text = CONFIG.read_text(encoding="utf-8")
        text, n = re.subn(r'(?m)^watchdog_secret\s*=\s*""\s*$', f'watchdog_secret = "{secret}"', text)
        if n != 1:
            sys.exit('Couldn\'t find `watchdog_secret = ""` in config.toml to fill in.')
        CONFIG.write_text(text, encoding="utf-8")
        print("Made a new watchdog_secret and saved it in config.toml.")

    lines = ["Add these in the Apps Script project: Project Settings > Script Properties.",
             "Property name on the left, value on the right. Copy the values exactly.", "",
             f"SECRET      {secret}", f"NTFY_TOPIC  {cfg.alerts.ntfy_topic}"]
    if cfg.alerts.ntfy_token:
        lines.append(f"NTFY_TOKEN  {cfg.alerts.ntfy_token}")
    out = ROOT / "scratch" / "watchdog-values.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    old = ROOT / "scratch" / "irrigation-watchdog.gs"   # the earlier version had them baked in
    if old.exists():
        old.unlink()
    print(f"Wrote {out}.")


if __name__ == "__main__":
    main()
