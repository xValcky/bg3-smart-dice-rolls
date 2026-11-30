/*
 * Copyright (C) 2026 Thanasis Petsas <thanpetsas@gmail.com>
 * Licence: MIT Licence
 */

#pragma once

#include <cstdint>

namespace SmartDiceRolls {
    void Init();

    // true while the dialogue roll with this generation is still waiting for
    // its result (takes g_dialogueRollMutex).
    bool IsAwaitingRoll(uint32_t generation);

    // same check for callers that already hold g_dialogueRollMutex.
    bool IsAwaitingRollLocked(uint32_t generation);
}
