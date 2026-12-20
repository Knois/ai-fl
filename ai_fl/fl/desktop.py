"""What FL's scripting API cannot do and macOS Accessibility can: keystrokes and the Add menu."""

from __future__ import annotations

import json
import subprocess
from typing import Literal

from .bridge import FLError

Kind = Literal["instrument", "effect"]

# Reads or presses items of the menu bar without opening a menu. FL names them in English.
MENU = """
function run([kind, wanted]) {
    const found = Application("System Events").applicationProcesses.whose({bundleIdentifier: "com.image-line.flstudio"});
    if (found.length !== 1) throw new Error(found.length + " copies of FL Studio are running, one is needed");
    const bar = found[0].menuBars[0].menuBarItems;
    if (!bar.name().includes("Add")) throw new Error("FL Studio shows no Add menu");
    let menu = bar["Add"].menus[0];
    if (kind === "effect") menu = menu.menuItems["Effect"].menus[0];
    const names = menu.menuItems.name();
    if (wanted === undefined) return JSON.stringify(names);
    if (!names.includes(wanted)) throw new Error(wanted + " is no longer in the Add menu");
    if (!found[0].frontmost()) throw new Error("FL Studio went to the background; leave it in front for a moment");
    const item = menu.menuItems[names.indexOf(wanted)];
    // The answer to a press can get lost while FL loads the plugin.
    try { item.click(); } catch (error) {}
    return "null";
}
"""
FRONT = """
tell application "System Events"
    set fl to first application process whose bundle identifier is "com.image-line.flstudio"
    set frontmost of fl to true
    repeat 20 times
        if frontmost of fl then exit repeat
        delay 0.1
    end repeat
    if not frontmost of fl then error "FL Studio did not come to the front"
end tell
delay 0.3
"""

# macOS lists FL's windows only while FL is in front.
CLOSE_DIALOG = """
on run {title}
    tell application "System Events"
        set fl to first application process whose bundle identifier is "com.image-line.flstudio"
        if not (exists (first window of fl whose name is title)) then return "no"
        if not frontmost of fl then error "FL Studio did not stay in front"
        key code 53
    end tell
    return "yes"
end run
"""

# Everything from here on in the menu is a command.
END_OF_PLUGINS = "Categories"
NOT_PLUGINS = {"More plugins...", "Plugin database", "Audio Clip", "Automation Clip"}


def osascript(*arguments: str, timeout: float = 15) -> str:
    done = subprocess.run(["osascript", *arguments], capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        problem = done.stderr.strip()
        if "1002" in problem or "not allowed" in problem or "-25211" in problem:
            raise FLError(
                "macOS did not allow control of FL Studio. In System Settings > Privacy & Security > Accessibility "
                "turn on the app this session runs in (VS Code or the terminal), then repeat the request."
            )
        raise FLError(f"macOS could not do this in FL Studio: {problem}")
    return done.stdout


def to_front() -> None:
    osascript("-e", FRONT)


def close_dialog(title: str) -> bool:
    """Cancel FL's dialog of this title. False if there is none."""
    to_front()
    return osascript("-e", CLOSE_DIALOG, title).strip() == "yes"


def offered(kind: Kind) -> list[str]:
    """The plugins in FL's Add menu, which holds the favorites of its plugin database."""
    names = json.loads(osascript("-l", "JavaScript", "-e", MENU, kind))
    if END_OF_PLUGINS not in names:
        raise FLError("FL's Add menu looks different than expected; nothing was added")
    names = names[: names.index(END_OF_PLUGINS)]
    return list(dict.fromkeys(name for name in names if name and name not in NOT_PLUGINS))


def add(kind: Kind, name: str) -> None:
    """Press the menu item, with FL in front. Whether a plugin appeared has to be read back from the project."""
    try:
        osascript("-l", "JavaScript", "-e", MENU, kind, name, timeout=60)
    except subprocess.TimeoutExpired:
        pass
