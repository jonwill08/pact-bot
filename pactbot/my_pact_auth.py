"""My Pact session and preference contract.

SQL migrations own linking, captain membership, and row-level security.
This module is the public shape Codex should consume. It does not sign users
in, talk to Discord, or change live league writes.
"""
from __future__ import annotations

SCHEMA_VERSION = 1
SESSION_KEYS = (
    "schema_version",
    "signed_in",
    "user_id",
    "linked",
    "link_status",
    "player_id",
    "gamertag",
    "display_name",
    "season",
    "team_id",
    "roster_status",
    "is_captain",
    "is_admin",
    "captain_team_id",
    "captain_team_name",
    "preferences",
    "preferences_updated_at",
)
PREFERENCE_KEYS = (
    "favorite_player_id",
    "favorite_team_id",
    "default_season",
    "sections",
)
SECTION_KEYS = ("logs", "ranks", "contracts")
LINK_STATUSES = (
    "signed_out",
    "no_discord_identity",
    "unlinked",
    "unverified",
    "linked",
)
FORBIDDEN_SESSION_KEYS = {
    "discord_id",
    "email",
    "identity",
    "identity_data",
    "links",
    "by_id",
    "verified_by_id",
    "by_name",
    "provider_id",
}

DEFAULT_PREFERENCES = {
    "favorite_player_id": None,
    "favorite_team_id": None,
    "default_season": None,
    "sections": {"logs": True, "ranks": True, "contracts": True},
}


class PreferenceError(ValueError):
    pass


def default_preferences() -> dict:
    return {
        "favorite_player_id": None,
        "favorite_team_id": None,
        "default_season": None,
        "sections": {"logs": True, "ranks": True, "contracts": True},
    }


def normalize_preferences(value) -> dict:
    incoming = {} if value is None else value
    if not isinstance(incoming, dict):
        raise PreferenceError("preferences must be an object")
    unknown = set(incoming) - set(PREFERENCE_KEYS)
    if unknown:
        raise PreferenceError("unknown preference key")

    def optional_text(key):
        if key not in incoming or incoming[key] in (None, ""):
            return None
        if not isinstance(incoming[key], str):
            raise PreferenceError(f"{key} must be a string or null")
        return incoming[key]

    season = optional_text("default_season")
    if season is not None and (len(season) < 2 or season[0] != "s" or not season[1:].isdigit()):
        raise PreferenceError("default_season must look like s4")

    sections = default_preferences()["sections"]
    if "sections" in incoming:
        raw = incoming["sections"]
        if not isinstance(raw, dict):
            raise PreferenceError("sections must be an object")
        extra = set(raw) - set(SECTION_KEYS)
        if extra:
            raise PreferenceError("unknown preference section")
        for key, flag in raw.items():
            if not isinstance(flag, bool):
                raise PreferenceError("preference sections must be booleans")
            sections[key] = flag

    return {
        "favorite_player_id": optional_text("favorite_player_id"),
        "favorite_team_id": optional_text("favorite_team_id"),
        "default_season": season,
        "sections": sections,
    }


def public_session(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise PreferenceError("session must be an object")
    leaked = set(payload) & FORBIDDEN_SESSION_KEYS
    if leaked:
        raise PreferenceError("session leaked a private field")
    missing = [key for key in SESSION_KEYS if key not in payload]
    if missing:
        raise PreferenceError("session is missing fields")
    extra = set(payload) - set(SESSION_KEYS)
    if extra:
        raise PreferenceError("session has unexpected fields")
    if payload["schema_version"] != SCHEMA_VERSION:
        raise PreferenceError("unsupported session schema")
    if payload["link_status"] not in LINK_STATUSES:
        raise PreferenceError("unknown link status")
    session = {key: payload[key] for key in SESSION_KEYS}
    session["preferences"] = normalize_preferences(payload["preferences"])
    return session

