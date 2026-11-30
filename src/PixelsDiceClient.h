/*
 * Copyright (C) 2026 Thanasis Petsas <thanpetsas@gmail.com>
 * Licence: MIT Licence
 *
 * Pipe client for communicating with the RealDiceCam companion app.
 * Sends roll requests, receives results, and auto-launches the companion app.
 */

#pragma once

#include <cstdint>
#include <string>

namespace PixelsDiceClient
{
    // start the background pipe client thread (connects to tray app).
    void start();

    // stop the pipe client thread and close the pipe.
    void stop();

    // queue a roll request to be sent to the tray app.
    // The result will be written into g_smartDiceResult when ready.
    void notifyTrayForRoll(const char* mode, uint32_t generation);

    // tell RealDiceCam (via \\.\pipe\RealDiceEvents) that the game resolved this
    // roll on its own (the player pressed the roll button themselves).
    // Non-blocking: the pipe write happens on a detached thread; dropped if no server.
    void notifyResolved(uint32_t generation, int32_t natural);
}
