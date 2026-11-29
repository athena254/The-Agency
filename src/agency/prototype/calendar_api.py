"""Owner-scoped calendar read models and owner-created event writes."""

from __future__ import annotations

import copy
import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Annotated, Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agency.admission.models import PilotError
from agency.prototype import workspaces_api as scopes
from agency.prototype.pilot import _boundary
from agency.prototype.planning_api import (
    DateOnly,
    RelatedResource,
    RequestId,
    Title,
    bind_request,
    binding_for,
    canonical_digest,
    conflict_response,
    ensure_binding_capacity,
    invalid_choice_response,
    is_date,
    new_id,
    now_iso,
    related_view,
    require_related,
    store_for,
)

router = APIRouter(prefix="/api/pilot/calendar", tags=["owner-calendar"])

MAX_DAYS = 62
_TZ_RE = re.compile(r"[A-Za-z0-9_+\-]{1,64}(?:/[A-Za-z0-9_+\-]{1,64}){0,4}\Z")
_LOCAL_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?\Z"
)
_ARTIFACT_KINDS = frozenset(
    {"cron_artifact", "systemd_artifact", "schedule_artifact", "forge_schedule_artifact"}
)
_TEMPORAL_KEYS = ("all_day", "date", "end_date", "start", "end", "time_zone")


class NonexistentLocal(Exception):
    def __init__(self, field: str) -> None:
        self.field = field


class AmbiguousLocal(Exception):
    def __init__(self, field: str, choices: list[str]) -> None:
        self.field = field
        self.choices = choices


class EventTimes(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    all_day: bool
    date: DateOnly | None = None
    end_date: DateOnly | None = None
    start: Annotated[str, Field(max_length=40)] | None = None
    end: Annotated[str, Field(max_length=40)] | None = None
    time_zone: Annotated[str, Field(max_length=64)] | None = None


class NewEvent(EventTimes):
    request_id: RequestId
    title: Title
    related_resource: RelatedResource | None = None


class PatchEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Annotated[int, Field(ge=1, le=2**31 - 1)]
    title: Title | None = None
    all_day: bool | None = None
    date: DateOnly | None = None
    end_date: DateOnly | None = None
    start: Annotated[str, Field(max_length=40)] | None = None
    end: Annotated[str, Field(max_length=40)] | None = None
    time_zone: Annotated[str, Field(max_length=64)] | None = None
    related_resource: RelatedResource | None = None

    @field_validator("title", "all_day")
    @classmethod
    def _not_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("field may not be null")
        return value


class DeleteEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Annotated[int, Field(ge=1, le=2**31 - 1)] | None = None


def zone_for(name: object) -> tzinfo:
    if type(name) is not str or _TZ_RE.fullmatch(name) is None:
        raise PilotError("invalid_request")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        pass
    from dateutil.tz import gettz  # type: ignore[import-untyped]

    zone = gettz(name)
    if zone is None:
        raise PilotError("invalid_request")
    return cast(tzinfo, zone)


def parse_local(value: object, field: str) -> datetime:
    if type(value) is not str or _LOCAL_RE.fullmatch(value) is None:
        raise NonexistentLocal(field)
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise NonexistentLocal(field) from None


def to_utc(naive: datetime, zone: tzinfo, field: str) -> datetime:
    first = naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
    second = naive.replace(tzinfo=zone, fold=1).astimezone(UTC)
    first_ok = first.astimezone(zone).replace(tzinfo=None) == naive
    second_ok = second.astimezone(zone).replace(tzinfo=None) == naive
    if not first_ok and not second_ok:
        raise NonexistentLocal(field)
    if first_ok and second_ok and first != second:
        raise AmbiguousLocal(field, [first.isoformat(), second.isoformat()])
    return first if first_ok else second


def normalize_times(values: dict[str, Any]) -> dict[str, Any]:
    if values.get("all_day") is True:
        if any(values.get(key) is not None for key in ("start", "end", "time_zone")):
            raise PilotError("invalid_request")
        start_date = values.get("date")
        if not is_date(start_date):
            raise PilotError("invalid_request")
        start_day = date.fromisoformat(cast(str, start_date))
        end_date = values.get("end_date")
        if end_date is not None:
            if not is_date(end_date):
                raise PilotError("invalid_request")
            end_day = date.fromisoformat(cast(str, end_date))
            if end_day <= start_day or (end_day - start_day).days > MAX_DAYS:
                raise PilotError("invalid_request")
        else:
            end_date = (start_day + timedelta(days=1)).isoformat()
        return {
            "all_day": True,
            "date": start_date,
            "end_date": end_date,
            "start_at": None,
            "end_at": None,
            "time_zone": None,
        }
    if values.get("all_day") is not False:
        raise PilotError("invalid_request")
    if any(values.get(key) is not None for key in ("date", "end_date")):
        raise PilotError("invalid_request")
    zone = zone_for(values.get("time_zone"))
    start = to_utc(parse_local(values.get("start"), "start"), zone, "start")
    end = to_utc(parse_local(values.get("end"), "end"), zone, "end")
    if end <= start or (end - start).days > MAX_DAYS:
        raise PilotError("invalid_request")
    return {
        "all_day": False,
        "date": None,
        "end_date": None,
        "start_at": start.isoformat(),
        "end_at": end.isoformat(),
        "time_zone": values["time_zone"],
    }


def event_view(record: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "id",
        "title",
        "all_day",
        "date",
        "end_date",
        "start_at",
        "end_at",
        "time_zone",
        "related_resource",
        "version",
        "created_at",
        "updated_at",
    )
    return {key: copy.deepcopy(record[key]) for key in keys}


def local_date(view: dict[str, Any], zone: tzinfo) -> str:
    if view["all_day"]:
        return str(view["date"])
    return datetime.fromisoformat(view["start_at"]).astimezone(zone).date().isoformat()


def confirmed_occurrences(
    request: Request, principal: Any, start: str, end: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    provider = getattr(request.app.state, "scheduler_occurrences", None)
    if not callable(provider):
        return [], {"available": False, "reason": "no_durable_confirmed_occurrence_source"}
    try:
        rows = provider(principal, start, end)
    except Exception:  # noqa: BLE001 — an unavailable source never yields fake entries.
        return [], {"available": False, "reason": "source_unavailable"}
    if not isinstance(rows, list):
        return [], {"available": False, "reason": "invalid_occurrence_source"}
    if len(rows) > 500:
        return [], {"available": False, "reason": "occurrence_source_exceeds_limit"}
    entries: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("owner_id") != principal.owner_id or row.get("state") != "confirmed":
            continue
        if row.get("kind") in _ARTIFACT_KINDS or row.get("generated") or row.get("artifact"):
            continue
        generator = row.get("generated_by")
        if isinstance(generator, str) and generator.startswith("agency.forge.scheduler"):
            continue
        oid, title = row.get("id"), row.get("title")
        if (
            not isinstance(oid, str)
            or not 1 <= len(oid) <= 128
            or not isinstance(title, str)
            or not 1 <= len(title) <= 200
        ):
            continue
        try:
            start_at = datetime.fromisoformat(row["start_at"])
            end_at = datetime.fromisoformat(row["end_at"])
        except (KeyError, ValueError, TypeError):
            continue
        if start_at.tzinfo is None or end_at.tzinfo is None or end_at <= start_at:
            continue
        version = row.get("version", 1)
        if type(version) is not int or not 1 <= version <= 2**31 - 1:
            continue
        entries.append(
            {
                "id": f"sched-{oid}",
                "title": title,
                "source": "scheduled_run",
                "all_day": False,
                "date": None,
                "end_date": None,
                "start_at": start_at.astimezone(UTC).isoformat(),
                "end_at": end_at.astimezone(UTC).isoformat(),
                "time_zone": row.get("time_zone")
                if isinstance(row.get("time_zone"), str)
                else "UTC",
                "related_resource": None,
                "version": version,
                "created_at": row.get("created_at")
                if isinstance(row.get("created_at"), str)
                else now_iso(),
                "updated_at": row.get("updated_at")
                if isinstance(row.get("updated_at"), str)
                else now_iso(),
            }
        )
    return entries, {"available": True, "reason": "durable_confirmed_occurrences"}


@router.get("")
async def calendar(request: Request) -> JSONResponse:
    pilot, principal, _ = await _boundary(request)
    start = request.query_params.get("start")
    end = request.query_params.get("end")
    zone_name = request.query_params.get("time_zone", "UTC")
    if not is_date(start) or not is_date(end):
        raise PilotError("invalid_request")
    start = cast(str, start)
    end = cast(str, end)
    span = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if not 1 <= span <= MAX_DAYS:
        raise PilotError("invalid_request")
    zone = zone_for(zone_name)
    window_start = datetime.combine(date.fromisoformat(start), time.min, tzinfo=zone).astimezone(
        UTC
    )
    window_end = datetime.combine(
        date.fromisoformat(end) + timedelta(days=1), time.min, tzinfo=zone
    ).astimezone(UTC)

    visible_events = scopes.scope_visible(request, "calendar_event")
    visible_items = scopes.scope_visible(request, "planning_item")
    store = store_for(request)
    bucket = store.bucket(principal.owner_id)
    with store.lock:
        events = [
            copy.deepcopy(row)
            for row in bucket.events.values()
            if visible_events is None or row["id"] in visible_events
        ]
        deadlines = [
            copy.deepcopy(row)
            for row in bucket.items.values()
            if row["due_date"] is not None
            and start <= row["due_date"] <= end
            and (visible_items is None or row["id"] in visible_items)
        ]
    occurrences, available = confirmed_occurrences(request, principal, start, end)
    if visible_events is not None:
        occurrences = []

    entries: list[dict[str, Any]] = []
    for record in events:
        if record["all_day"]:
            if not start <= record["date"] <= end:
                continue
        elif not (
            datetime.fromisoformat(record["start_at"]) < window_end
            and datetime.fromisoformat(record["end_at"]) > window_start
        ):
            continue
        view = event_view(record)
        view["source"] = "planned_event"
        view["local_date"] = local_date(view, zone)
        view["related_resource"] = await related_view(
            request, pilot, principal, record["related_resource"]
        )
        entries.append(view)
    for record in deadlines:
        entries.append(
            {
                "id": f"due-{record['id']}",
                "title": record["title"],
                "source": "due_date",
                "all_day": True,
                "date": record["due_date"],
                "end_date": record["due_date"],
                "start_at": None,
                "end_at": None,
                "time_zone": None,
                "related_resource": {
                    "kind": "planning_item",
                    "id": record["id"],
                },
                "version": record["version"],
                "created_at": record["created_at"],
                "updated_at": record["updated_at"],
                "local_date": record["due_date"],
            }
        )
    for occurrence in occurrences:
        occurrence["local_date"] = local_date(occurrence, zone)
        entries.append(occurrence)
    entries.sort(key=lambda entry: (entry.get("local_date") or "", entry["id"]))
    return JSONResponse(
        content={
            "start": start,
            "end": end,
            "time_zone": zone_name,
            "sources": {
                "due_date": {"available": True, "reason": "owner_planning_deadlines"},
                "planned_event": {"available": True, "reason": "owner_calendar_events"},
                "scheduled_run": available,
            },
            "entries": entries,
        }
    )


async def replay_event(
    request: Request, pilot: Any, principal: Any, record: dict[str, Any]
) -> JSONResponse:
    view = event_view(record)
    view["related_resource"] = await related_view(
        request, pilot, principal, view["related_resource"]
    )
    return JSONResponse(status_code=200, content={"event": view, "replayed": True})


async def _create_or_replay(request: Request) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        payload = NewEvent.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    digest = canonical_digest(body)
    store = store_for(request)
    bucket = store.bucket(principal.owner_id)
    with store.lock:
        existing, replayed = binding_for(bucket, payload.request_id, "calendar_create", digest)
        snapshot = copy.deepcopy(bucket.events.get(existing or "")) if replayed else None
    if replayed:
        if snapshot is None:
            raise PilotError("not_found")
        return await replay_event(request, pilot, principal, snapshot)
    try:
        normalized = normalize_times({key: getattr(payload, key) for key in _TEMPORAL_KEYS})
    except NonexistentLocal as exc:
        return invalid_choice_response(
            "Local time does not exist in the selected time zone.", field=exc.field
        )
    except AmbiguousLocal as exc:
        return invalid_choice_response(
            "Ambiguous local time; choose an offset.", field=exc.field, offsets=exc.choices
        )
    related = await require_related(request, pilot, principal, payload.related_resource)
    with store.edit(principal.owner_id):
        existing, replayed = binding_for(bucket, payload.request_id, "calendar_create", digest)
        if replayed:
            snapshot = copy.deepcopy(bucket.events.get(existing or ""))
        else:
            if len(bucket.events) >= 500:
                raise PilotError("quota")
            ensure_binding_capacity(bucket, payload.request_id)
            bucket.sequence += 1
            record = {
                "id": new_id("evt"),
                "title": payload.title,
                **normalized,
                "related_resource": related,
                "version": 1,
                "created_at": now_iso(),
                "updated_at": now_iso(),
                "seq": bucket.sequence,
            }
            bucket.events[record["id"]] = record
            bind_request(bucket, payload.request_id, "calendar_create", digest, record["id"])
            snapshot = copy.deepcopy(record)
            store.persist(principal.owner_id)
    if replayed:
        if snapshot is None:
            raise PilotError("not_found")
        return await replay_event(request, pilot, principal, snapshot)
    assert snapshot is not None
    view = event_view(snapshot)
    view["related_resource"] = related
    return JSONResponse(status_code=202, content={"event": view, "replayed": False})


@router.post("/events")
async def create_event(request: Request) -> JSONResponse:
    return await _create_or_replay(request)


@router.patch("/events/{event_id}")
async def patch_event(request: Request, event_id: str) -> JSONResponse:
    pilot, principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        payload = PatchEvent.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    if not event_id or len(event_id) > 128:
        raise PilotError("not_found")
    scopes.scope_open(request, "calendar_event", event_id)
    provided = payload.model_dump(exclude_unset=True, exclude={"version"})
    normalized: dict[str, Any] | None = None
    if any(key in provided for key in _TEMPORAL_KEYS):
        if payload.all_day is None:
            raise PilotError("invalid_request")
        values = {key: provided.get(key) for key in _TEMPORAL_KEYS}
        values["all_day"] = payload.all_day
        try:
            normalized = normalize_times(values)
        except NonexistentLocal as exc:
            return invalid_choice_response(
                "Local time does not exist in the selected time zone.", field=exc.field
            )
        except AmbiguousLocal as exc:
            return invalid_choice_response(
                "Ambiguous local time; choose an offset.", field=exc.field, offsets=exc.choices
            )
    related = (
        await require_related(request, pilot, principal, payload.related_resource)
        if "related_resource" in provided and payload.related_resource is not None
        else None
    )
    store = store_for(request)
    bucket = store.bucket(principal.owner_id)
    with store.edit(principal.owner_id):
        record = bucket.events.get(event_id)
        if record is None:
            raise PilotError("not_found")
        stale = record["version"] != payload.version
        if stale:
            fresh = event_view(record)
            latest_related = copy.deepcopy(record["related_resource"])
        else:
            for key, value in provided.items():
                if key not in _TEMPORAL_KEYS and key != "related_resource":
                    record[key] = value
            if normalized is not None:
                record.update(normalized)
            if "related_resource" in provided:
                record["related_resource"] = related
            record["version"] += 1
            record["updated_at"] = now_iso()
            fresh = event_view(record)
            latest_related = copy.deepcopy(record["related_resource"])
            store.persist(principal.owner_id)
    fresh["related_resource"] = await related_view(request, pilot, principal, latest_related)
    return conflict_response("event", fresh) if stale else JSONResponse(content=fresh)


@router.delete("/events/{event_id}")
async def delete_event(request: Request, event_id: str) -> JSONResponse:
    _pilot, principal, body = await _boundary(request, write=True)
    if body is None:
        raise PilotError("invalid_request")
    try:
        payload = DeleteEvent.model_validate(body)
    except ValidationError:
        raise PilotError("invalid_request") from None
    query_version = request.query_params.get("version")
    if query_version is not None and (
        re.fullmatch(r"[0-9]{1,10}", query_version) is None
        or not 1 <= int(query_version) <= 2**31 - 1
    ):
        raise PilotError("invalid_request")
    version = (
        payload.version
        if payload.version is not None
        else (int(query_version) if query_version is not None else None)
    )
    if version is None or (query_version is not None and payload.version != int(query_version)):
        raise PilotError("invalid_request")
    if not event_id or len(event_id) > 128:
        raise PilotError("not_found")
    scopes.scope_open(request, "calendar_event", event_id)
    store = store_for(request)
    bucket = store.bucket(principal.owner_id)
    with store.edit(principal.owner_id):
        record = bucket.events.get(event_id)
        if record is None:
            raise PilotError("not_found")
        if record["version"] != version:
            response = conflict_response("event", event_view(record))
        else:
            del bucket.events[event_id]
            response = JSONResponse(content={"deleted": True, "id": event_id})
            store.persist(principal.owner_id)
    return response
