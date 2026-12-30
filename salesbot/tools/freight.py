"""Tools for the freight sales team."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from .. import freight
from ..freight import desk, sources
from .base import Tool, ToolContext, ToolError, schema, string
from .outbound import queue_or_send

LEAD = {"type": "integer", "description": "Prospect ID"}
SHOWN = ("lead_id", "company", "name", "phone", "email", "city", "state", "country", "products", "trailer", "size",
         "lanes", "volume", "status", "do")


def _tool(name: str, description: str, parameters: dict[str, Any], run: Callable[..., Awaitable[Any]]) -> Tool:
    async def handler(args: dict[str, Any], ctx: ToolContext) -> str:
        try:
            result = await run(ctx, **args)
        except desk.FreightError as exc:
            raise ToolError(str(exc)) from exc
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)

    return Tool(name, description, parameters, handler)


async def _find(ctx: ToolContext, source: str, product: str, state: str = "", limit: int = 50) -> str:
    added = await desk.find(ctx.store, ctx.settings, source, product, state, limit)
    return f"Added {added} new shippers." if added else "No new shippers. Try another product, state or source."


async def _work_list(ctx: ToolContext, limit: int = 25) -> Any:
    rows = await desk.due(ctx.store, max(1, min(limit, 100)))
    return [{k: r[k] for k in SHOWN if r[k]} for r in rows] or "Nobody is due today. Find more shippers."


async def _prospect(ctx: ToolContext, lead_id: int) -> Any:
    row = await desk.prospect(ctx.store, lead_id)
    return row | {"email_problems": await desk.email_problems(ctx.store, row), "history": await desk.history(ctx.store, lead_id)}


async def _update(ctx: ToolContext, lead_id: int, **facts: str) -> str:
    await desk.update(ctx.store, lead_id, **facts)
    return "Saved."


async def _log(ctx: ToolContext, lead_id: int, channel: str, outcome: str, note: str = "", follow_up: str = "") -> Any:
    return await desk.log(ctx.store, lead_id, channel, outcome, note, follow_up, ctx.agent_name)


async def _email(ctx: ToolContext, lead_id: int, subject: str, body: str) -> str:
    return await queue_or_send("email", await desk.write_email(ctx.store, ctx.settings, lead_id, subject, body), ctx)


async def _batch(ctx: ToolContext, subject: str = desk.SUBJECT, body: str = desk.BODY, limit: int = 25, product: str = "",
                 state: str = "") -> str:
    return await send_batch(ctx, subject, body, limit, product, state)


async def send_batch(ctx: ToolContext, subject: str, body: str, limit: int, product: str = "", state: str = "") -> str:
    emails = await desk.write_batch(ctx.store, ctx.settings, subject, body, limit, product, state)
    if not emails:
        return "Nobody due today can be emailed. Find more shippers, or work the call list."
    done = 0
    for email in emails:
        try:
            await queue_or_send("email", email, ctx)
        except ToolError as exc:
            return f"Stopped after {done} emails: {exc}"
        done += 1
    return f"{done} emails written and waiting for the owner's approval." if ctx.settings.require_approval else f"{done} emails sent."


async def _opt_out(ctx: ToolContext, address: str = "", lead_id: int | None = None) -> str:
    if not address and lead_id is None:
        raise ToolError("Give an address or a lead_id.")
    return await desk.opt_out(ctx.store, address, lead_id)


async def _playbook(ctx: ToolContext, chapter: str) -> str:
    if chapter not in freight.CHAPTERS:
        raise ToolError(f"Chapters: {', '.join(freight.CHAPTERS)}")
    return freight.chapter(chapter)


async def _results(ctx: ToolContext) -> Any:
    return await desk.results(ctx.store)


PLACEHOLDERS = "May use {greeting}, {company}, {reason}, {products}, {city} and {state}"

FREIGHT_TOOLS = (
    _tool("freight_find_shippers", "Add shippers with FTL or FCL freight from free government records. Skips companies already "
          "on the list, so the same search again brings the next ones.", schema({
              "source": {"type": "string", "enum": list(sources.SOURCES)},
              "product": string(f"us_fleets: one of {', '.join(sources.CARGO)}. Other sources: a plain word such as beef; "
                                "canada_importers also takes the start of an HS code"),
              "state": string("Two-letter state or province. Empty for all"),
              "limit": {"type": "integer", "description": "Most to add, default 50, up to 1000"}}, ["source", "product"]), _find),
    _tool("freight_work_list", "Who to reach today and how, warmest first.",
          schema({"limit": {"type": "integer", "description": "Default 25, up to 100"}}), _work_list),
    _tool("freight_prospect", "Everything about one prospect: freight, contact, history, and whether they may be emailed.",
          schema({"lead_id": LEAD}, ["lead_id"]), _prospect),
    _tool("freight_update", "Save what you learned about a prospect. Only details you saw or were told.", schema({
        "lead_id": LEAD, "contact": string("Name of the person who books freight"), "phone": string("Their phone"),
        "email": string("Their email, never guessed from a pattern"),
        "email_basis": {"type": "string", "enum": list(desk.BASES),
                        "description": "published only when the company shows it on its own page for business contact, "
                                       "with no notice refusing marketing"},
        "email_source": string("The exact web page or person the email came from"),
        "lanes": string("Pickup and delivery cities"), "trailer": string("Van, reefer, flatbed or container size"),
        "volume": string("Loads or containers per week or month"), "products": string("What they ship"),
        "note": string("Anything else worth remembering")}, ["lead_id"]), _update),
    _tool("freight_log", "Record a call or a reply and set the next follow-up. Only record what really happened.", schema({
        "lead_id": LEAD, "channel": {"type": "string", "enum": ["call", "email", "other"]},
        "outcome": {"type": "string", "enum": list(desk.OUTCOMES)}, "note": string("What was said"),
        "follow_up": string("Next contact as YYYY-MM-DD. Needed for call_back")}, ["lead_id", "channel", "outcome"]), _log),
    _tool("freight_email", "Write one personal sales email to a prospect. Company details and the opt-out line are added.",
          schema({"lead_id": LEAD, "subject": string("Subject"), "body": string("Body, under 100 words")},
                 ["lead_id", "subject", "body"]), _email),
    _tool("freight_email_batch", "Write an email to every prospect due today who may be emailed. Leave subject and body out "
          "to use the standard first email.", schema({
              "subject": string(PLACEHOLDERS), "body": string(PLACEHOLDERS), "product": string("Only this product"),
              "state": string("Only this state"), "limit": {"type": "integer", "description": "Default 25, up to 200"}}), _batch),
    _tool("freight_opt_out", "Stop all contact with a person, or a whole company by its domain. Use at once when anyone asks.",
          schema({"address": string("Email, phone or company domain"), "lead_id": LEAD}), _opt_out),
    _tool("freight_playbook", "Read a chapter of the freight sales playbook.",
          schema({"chapter": {"type": "string", "enum": list(freight.CHAPTERS)}}, ["chapter"]), _playbook),
    _tool("freight_results", "Prospects by stage, today's calls and emails, and which products and states get answers.",
          schema({}), _results),
)
