"""Recover from a track that Lavalink could not play (e.g. SoundCloud stream 404).

When a track fails to load we look the same song up on another source and
play that instead. Each failed track is retried at most once per player so a
broken pair of sources can't ping-pong forever.
"""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

import wavelink

if TYPE_CHECKING:
    from .player import GuildPlayer

log = logging.getLogger(__name__)


def fallback_query(track: Any) -> str | None:
    """Build a search string for the same song on a *different* source.

    Returns None if the track has no usable title.
    """
    title = (getattr(track, "title", None) or "").strip()
    if not title:
        return None
    author = (getattr(track, "author", None) or "").strip()
    source = (getattr(track, "source", None) or "").lower()

    if author and author.lower() not in title.lower():
        text = f"{author} - {title}"
    else:
        text = title

    if "youtube" in source:
        return f"scsearch:{text}"
    # soundcloud, spotify-resolved, http, unknown → try YouTube.
    return f"ytsearch:{text}"


_VIDEO_LABEL = r"(?:official (?:music |lyric )?video|official audio|music video|lyric video|lyrics?)"
_VIDEO_SUFFIX = re.compile(
    rf"\s*(?:\(\s*{_VIDEO_LABEL}\s*\)|\[\s*{_VIDEO_LABEL}\s*\])\s*$",
    re.IGNORECASE,
)
_ARTIST_SEPARATOR = re.compile(r"\s+[-–—]\s+")


def _clean_soundcloud_query(track: Any) -> str | None:
    if "youtube" not in (getattr(track, "source", None) or "").lower():
        return None
    title = (getattr(track, "title", None) or "").strip()
    clean = title
    while shortened := _VIDEO_SUFFIX.sub("", clean):
        if shortened == clean:
            break
        clean = shortened

    artist, *song = _ARTIST_SEPARATOR.split(clean, maxsplit=1)
    if artist and song and song[0]:
        # A YouTube channel (e.g. RHINO) is not necessarily the artist.
        text = f"{artist} {song[0]}"
    elif clean != title:
        author = (getattr(track, "author", None) or "").strip()
        text = f"{author} {clean}" if author and author.casefold() not in clean.casefold() else clean
    else:
        return None
    return "scsearch:" + " ".join(text.split())


def _track_key(track: Any) -> str:
    return str(getattr(track, "identifier", None) or getattr(track, "uri", None) or getattr(track, "title", ""))


async def find_fallback(track: Any) -> Any | None:
    """Search the alternate source; return the best hit or None. Never raises."""
    query = fallback_query(track)
    if query is None:
        return None
    async def search(candidate: str) -> Any | None:
        try:
            results = await wavelink.Playable.search(candidate, source=None)
        except wavelink.LavalinkLoadException:
            return None
        except Exception:
            log.exception("Fallback search failed for %r", candidate)
            return None
        if not results:
            return None
        hits = results.tracks if isinstance(results, wavelink.Playlist) else results
        failed_key = _track_key(track)
        return next((hit for hit in hits if _track_key(hit) != failed_key), None)

    hit = await search(query)
    if hit is not None:
        return hit
    clean_query = _clean_soundcloud_query(track)
    if clean_query and clean_query.casefold() != query.casefold():
        return await search(clean_query)
    return None


async def try_fallback(gp: "GuildPlayer", failed: Any) -> Any | None:
    """Play a replacement for `failed` on gp. Returns the replacement or None.

    Only one attempt per failed track per player.
    """
    key = _track_key(failed)
    if not key or key in gp.fallback_tried:
        return None
    gp.fallback_tried.add(key)

    replacement = await find_fallback(failed)
    if replacement is None:
        log.info("No fallback found for %r", getattr(failed, "title", failed))
        return None

    requester = getattr(failed, "requester_name", None) or gp.requesters.get(key)
    if requester:
        replacement.requester_name = requester
        ident = getattr(replacement, "identifier", None)
        if ident:
            gp.requesters[ident] = requester

    log.info(
        "Falling back %r (%s) -> %r (%s)",
        getattr(failed, "title", "?"), getattr(failed, "source", "?"),
        getattr(replacement, "title", "?"), getattr(replacement, "source", "?"),
    )
    await gp.wl.play(replacement)
    return replacement
