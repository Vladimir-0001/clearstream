"""Clearstream's opening engine: deadline-based Get & play downloads (docs/OPENING-ENGINE.md)."""

# The engine API's version, frozen as v1 on 2026-11-27 (docs/OPENING-ENGINE.md "The engine's API (v1, frozen)").
# Any change to an endpoint, a field or the socket path is an announced v2: the adapter (app/engine.py) reads it from
# GET /api/v2/clearstream/health.
API_VERSION = 1
# Round 2, additive within v1: health's "focus" says how focus calls are kept. "file": one window per file (each call
# moves only its file's); absent (engines before it): one per torrent, a call naming another file replaces it. The
# adapter (app/engine.py) sends every file's window only when it reads "file".
FOCUS_MODE = "file"
