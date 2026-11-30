"""Pipe protocol shared with the mod DLL (src/PixelsDiceClient.cpp).

Roll pipe (DLL is the client, one long-lived connection, request -> response):
  {"mode": "normal|advantage|disadvantage", "generation": N}
      -> {"mode": .., "generation": N, "die1": X[, "die2": Y]}   physical roll
      -> {"mode": .., "generation": N, "electronic": true}       let the game roll
      -> {"error": "cancelled" | "timeout" | ...}                  do nothing
  {"action": "click", "mode": ..}  -> {"ok": true}   (we click the in-game dice button)

Events pipe (DLL connects, writes one line, disconnects; no response):
  {"event": "resolved", "generation": N, "natural": X}   the game rolled by itself
"""

ROLL_PIPE = r"\\.\pipe\RealDiceRoll"
EVENTS_PIPE = r"\\.\pipe\RealDiceEvents"

MODES = ("normal", "advantage", "disadvantage")


def dice_needed(mode: str) -> int:
    return 2 if mode in ("advantage", "disadvantage") else 1
