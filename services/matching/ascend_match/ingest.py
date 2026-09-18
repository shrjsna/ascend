"""Event ingestion pipeline: compliant parsers (JSON-LD, iCal, API), normalisation, deduplication.

Design principle: prefer public APIs, RSS/iCal feeds, and schema.org/Event JSON-LD over
fragile HTML scraping. Every ingested event is normalised, tagged with skills via
SkillExtractor, and deduplicated across sources by (time proximity + geo proximity +
title token similarity).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable

from .extract import SkillExtractor
from .geo import haversine_km

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_JSONLD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_KIND_CUES = {
    "hackathon": re.compile(r"\b(hackathon|hack\s*fest|buildathon|ideathon|codejam|sprint)\b", re.I),
    "workshop": re.compile(r"\b(workshop|bootcamp|hands[\s-]on|lab|masterclass|tutorial)\b", re.I),
    "meetup": re.compile(r"\b(meetup|meet[\s-]up|community|mixer|talk|conference|summit)\b", re.I),
}


@dataclass
class RawEvent:
    """Unnormalised record emitted by any source connector."""
    source: str                      # e.g. "devfolio", "unstop", "luma", "meetup", "ical"
    source_id: str
    title: str
    description: str
    starts_at: datetime
    ends_at: datetime | None = None
    lat: float | None = None
    lng: float | None = None
    venue_name: str = ""
    city: str = ""
    is_online: bool = False
    url: str = ""
    kind_hint: str | None = None
    tags: tuple[str, ...] = ()
    organizer: str = ""


@dataclass
class Event:
    """Canonical deduplicated event stored in the index."""
    id: str
    title: str
    description: str
    kind: str                        # hackathon | meetup | workshop
    starts_at: datetime
    ends_at: datetime
    lat: float | None
    lng: float | None
    venue_name: str = ""
    city: str = ""
    is_online: bool = False
    url: str = ""
    organizer: str = ""
    skills: dict[str, float] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)   # source -> source_id
    attendee_ids: set[str] = field(default_factory=set)
    popularity: float = 0.0          # normalised 0..1 signal (RSVPs / registrations)


def _norm_dt(dt: datetime | str | None) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        s = dt.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def infer_kind(title: str, description: str, hint: str | None = None) -> str:
    if hint and hint.lower() in _KIND_CUES:
        return hint.lower()
    text = f"{title} {description}"
    for kind, pat in _KIND_CUES.items():
        if pat.search(text):
            return kind
    return "meetup"


def _title_tokens(title: str) -> set[str]:
    stop = {"the", "a", "an", "in", "at", "on", "of", "for", "and", "to", "2025", "2026", "2027"}
    return {t for t in _TOKEN_RE.findall(title.lower()) if t not in stop and len(t) > 1}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# ------------------------------------------------------------------ parsers

def parse_jsonld_events(html: str, source: str = "jsonld") -> list[RawEvent]:
    """Extract schema.org/Event blocks from HTML (works on Luma, Eventbrite, Meetup, Devpost, etc.)."""
    out: list[RawEvent] = []
    for m in _JSONLD_RE.finditer(html):
        try:
            blob = json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            continue
        items = blob if isinstance(blob, list) else blob.get("@graph", [blob])
        for obj in items:
            if not isinstance(obj, dict):
                continue
            t = obj.get("@type", "")
            types = t if isinstance(t, list) else [t]
            if not any("Event" in str(x) for x in types):
                continue
            starts = _norm_dt(obj.get("startDate"))
            if not starts:
                continue
            ends = _norm_dt(obj.get("endDate"))
            loc = obj.get("location") or {}
            if isinstance(loc, list):
                loc = loc[0] if loc else {}
            geo = loc.get("geo") or {}
            addr = loc.get("address") or {}
            lat = float(geo["latitude"]) if "latitude" in geo else None
            lng = float(geo["longitude"]) if "longitude" in geo else None
            is_online = (
                "VirtualLocation" in str(loc.get("@type", ""))
                or "Online" in str(obj.get("eventAttendanceMode", ""))
                or (lat is None and lng is None)
            )
            url = str(obj.get("url", ""))
            sid = url or hashlib.sha1(f"{obj.get('name','')}|{starts.isoformat()}".encode()).hexdigest()[:12]
            out.append(RawEvent(
                source=source,
                source_id=sid,
                title=str(obj.get("name", "")).strip(),
                description=str(obj.get("description", "")).strip(),
                starts_at=starts,
                ends_at=ends,
                lat=lat,
                lng=lng,
                venue_name=str(loc.get("name", "")),
                city=str(addr.get("addressLocality", "")) if isinstance(addr, dict) else "",
                is_online=is_online,
                url=url,
                organizer=str((obj.get("organizer") or {}).get("name", ""))
                if isinstance(obj.get("organizer"), dict) else "",
            ))
    return out


def parse_ical_events(ics_text: str, source: str = "ical") -> list[RawEvent]:
    """Minimal RFC 5545 VEVENT parser (calendar feeds from colleges, GDG, Luma, Meetup)."""
    out: list[RawEvent] = []
    in_event = False
    fields: dict[str, str] = {}
    # Unfold folded lines (CRLF + space/tab)
    unfolded = re.sub(r"\r?\n[ \t]", "", ics_text)
    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        if line == "BEGIN:VEVENT":
            in_event, fields = True, {}
        elif line == "END:VEVENT" and in_event:
            in_event = False
            dt_s = _parse_ics_dt(fields.get("DTSTART"))
            if not dt_s or "SUMMARY" not in fields:
                continue
            dt_e = _parse_ics_dt(fields.get("DTEND"))
            lat, lng = None, None
            if "GEO" in fields and ";" in fields["GEO"]:
                try:
                    a, b = fields["GEO"].split(";", 1)
                    lat, lng = float(a), float(b)
                except ValueError:
                    pass
            loc = fields.get("LOCATION", "")
            is_online = lat is None and (not loc or "online" in loc.lower() or "zoom" in loc.lower())
            out.append(RawEvent(
                source=source,
                source_id=fields.get("UID", f"{fields['SUMMARY']}-{dt_s.isoformat()}"),
                title=fields["SUMMARY"].replace(r"\,", ",").replace(r"\n", " "),
                description=fields.get("DESCRIPTION", "").replace(r"\,", ",").replace(r"\n", "\n"),
                starts_at=dt_s,
                ends_at=dt_e,
                lat=lat,
                lng=lng,
                venue_name=loc,
                is_online=is_online,
                url=fields.get("URL", ""),
            ))
        elif in_event and ":" in line:
            k, v = line.split(":", 1)
            fields[k.split(";", 1)[0].upper()] = v
    return out


def _parse_ics_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    v = val.strip()
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d"):
        try:
            dt = datetime.strptime(v, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ deduplication & ingestion

class EventIngestor:
    """Normalises, tags skills, and deduplicates events coming from multiple sources."""

    def __init__(self, extractor: SkillExtractor, dedupe_km: float = 1.5, dedupe_hours: float = 6.0,
                 title_sim_threshold: float = 0.55):
        self.extractor = extractor
        self.dedupe_km = dedupe_km
        self.dedupe_hours = dedupe_hours
        self.title_sim_threshold = title_sim_threshold
        self.events: dict[str, Event] = {}
        self._by_source: dict[tuple[str, str], str] = {}
        self._tokens: dict[str, set[str]] = {}

    def ingest(self, raw_events: Iterable[RawEvent]) -> tuple[list[Event], int]:
        """Ingest a batch; returns (added_or_updated_events, merged_duplicate_count)."""
        touched: list[Event] = []
        merged = 0
        for raw in raw_events:
            ev, was_merged = self._upsert_one(raw)
            if was_merged:
                merged += 1
            touched.append(ev)
        return touched, merged

    def _upsert_one(self, raw: RawEvent) -> tuple[Event, bool]:
        starts = _norm_dt(raw.starts_at)
        assert starts is not None
        ends = _norm_dt(raw.ends_at) or starts
        if ends <= starts:
            from datetime import timedelta
            ends = starts + timedelta(hours=3)

        text = f"{raw.title}\n{raw.description}\n{' '.join(raw.tags)}"
        counts = self.extractor.extract(text)
        max_c = max(counts.values(), default=1)
        skills = {s: min(1.0, 0.5 + 0.5 * (c / max_c)) for s, c in counts.items()}
        tokens = _title_tokens(raw.title)

        # 1. Exact source match
        existing_id = self._by_source.get((raw.source, raw.source_id))
        if existing_id and existing_id in self.events:
            ev = self.events[existing_id]
            self._merge_into(ev, raw, starts, ends, skills)
            return ev, False

        # 2. Cross-source fuzzy deduplication (same time window + same place/online + similar title)
        for eid, ev in self.events.items():
            if abs((ev.starts_at - starts).total_seconds()) > self.dedupe_hours * 3600:
                continue
            if raw.is_online != ev.is_online:
                continue
            if not raw.is_online and raw.lat is not None and ev.lat is not None:
                if haversine_km(raw.lat, raw.lng, ev.lat, ev.lng) > self.dedupe_km:
                    continue
            if _jaccard(tokens, self._tokens[eid]) >= self.title_sim_threshold:
                self._merge_into(ev, raw, starts, ends, skills)
                self._by_source[(raw.source, raw.source_id)] = eid
                return ev, True

        # 3. New canonical event
        eid = hashlib.sha1(f"{raw.source}:{raw.source_id}".encode()).hexdigest()[:16]
        ev = Event(
            id=eid,
            title=raw.title,
            description=raw.description,
            kind=infer_kind(raw.title, raw.description, raw.kind_hint),
            starts_at=starts,
            ends_at=ends,
            lat=raw.lat,
            lng=raw.lng,
            venue_name=raw.venue_name,
            city=raw.city,
            is_online=raw.is_online,
            url=raw.url,
            organizer=raw.organizer,
            skills=skills,
            sources={raw.source: raw.source_id},
        )
        self.events[eid] = ev
        self._by_source[(raw.source, raw.source_id)] = eid
        self._tokens[eid] = tokens
        return ev, False

    @staticmethod
    def _merge_into(ev: Event, raw: RawEvent, starts: datetime, ends: datetime, skills: dict[str, float]):
        ev.sources[raw.source] = raw.source_id
        if len(raw.description) > len(ev.description):
            ev.description = raw.description
        if not ev.venue_name and raw.venue_name:
            ev.venue_name = raw.venue_name
        if not ev.url and raw.url:
            ev.url = raw.url
        if ev.lat is None and raw.lat is not None:
            ev.lat, ev.lng, ev.is_online = raw.lat, raw.lng, raw.is_online
        for s, w in skills.items():
            ev.skills[s] = max(ev.skills.get(s, 0.0), w)
