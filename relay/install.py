"""Add the LAN relay to an upstream checkout: python relay/install.py <upstream>.

It copies two new files and adds two lines to camera.py. It stops with an error,
so nothing is released, if camera.py no longer has exactly one place for them.
"""

import re
import shutil
import sys
from pathlib import Path

_IMPORT_BEFORE = re.compile(r"^from \.runtime import .*$", re.MULTILINE)
_CALL_AFTER = re.compile(r"^( +)await super\(\)\.async_added_to_hass\(\)\n", re.MULTILINE)
_IMPORT = "from .lan_relay import attach as attach_lan_relay\n"
# One port serves one camera, so a Video Keypad (it has a preview) never gets the relay.
_CALL = (
    "attach_lan_relay(",
    "    self,",
    "    enabled=not self._audio and self._media.supports_stream and self._media.preview is None,",
    ")",
)


def _once(pattern: re.Pattern[str], text: str) -> re.Match[str]:
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        sys.exit(f"camera.py: expected 1 match for {pattern.pattern!r}, found {len(matches)}")
    return matches[0]


def main(upstream: Path) -> None:
    """Install the relay into the upstream tree."""
    here = Path(__file__).resolve().parent
    component = upstream / "custom_components" / "myq"
    camera = component / "camera.py"
    text = camera.read_text(encoding="utf-8")
    for name in ("self._audio", "self._media.supports_stream", "def stream_source"):
        if name.removeprefix("self._media.") not in text:
            sys.exit(f"camera.py no longer has {name!r}")
    if (component / "lan_relay.py").exists():
        sys.exit("upstream already has lan_relay.py")
    call = _once(_CALL_AFTER, text)
    lines = "".join(f"{call[1]}{line}\n" for line in _CALL)
    text = text[: call.end()] + lines + text[call.end() :]
    anchor = _once(_IMPORT_BEFORE, text)
    text = text[: anchor.start()] + _IMPORT + text[anchor.start() :]
    camera.write_text(text, encoding="utf-8")
    shutil.copyfile(here / "lan_relay.py", component / "lan_relay.py")
    shutil.copyfile(here / "test_lan_relay.py", upstream / "tests" / "test_lan_relay.py")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
