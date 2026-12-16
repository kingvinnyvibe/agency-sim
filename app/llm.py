"""Claude API calls (official Anthropic Python SDK). Only work jobs and planning call this.

The API key is read by the SDK from ANTHROPIC_API_KEY (or an `ant auth login` profile).
"""

import json
import logging
from dataclasses import dataclass, field

from . import config, db

log = logging.getLogger("agency.llm")
_client = None


class LLMError(Exception):
    pass


@dataclass
class Result:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    searches: int = 0
    cost_usd: float = 0.0
    sources: list = field(default_factory=list)
    truncated: bool = False


def client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(max_retries=3)
    return _client


def call(model: str, system: str, user: str, *, effort: str = "medium", max_tokens: int = 32000,
         web_search: bool = False, json_schema: dict | None = None) -> Result:
    import anthropic

    messages = [{"role": "user", "content": user}]
    kwargs = dict(model=model, max_tokens=max_tokens, system=system,
                  thinking={"type": "adaptive"}, output_config={"effort": effort})
    if json_schema:
        kwargs["output_config"]["format"] = {"type": "json_schema", "schema": json_schema}
    if model in config.FALLBACK_MODELS:
        # If a safety classifier declines, the API retries on a suitable fallback model.
        kwargs["betas"] = ["server-side-fallback-2026-07-01"]
        kwargs["fallbacks"] = "default"
    if web_search:
        kwargs["tools"] = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 8}]

    total_in = total_out = searches = 0
    cost = 0.0
    texts, sources = [], []
    container = None
    try:
        for _ in range(6):  # initial request + up to 5 resumes of a paused server-tool turn
            extra = {"container": container} if container else {}
            with client().beta.messages.stream(messages=messages, **kwargs, **extra) as stream:
                msg = stream.get_final_message()
            used_model = getattr(msg, "model", model) or model
            u = msg.usage
            i_tok = (u.input_tokens or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0) \
                + (getattr(u, "cache_read_input_tokens", 0) or 0)
            o_tok = u.output_tokens or 0
            s_cnt = getattr(getattr(u, "server_tool_use", None), "web_search_requests", 0) or 0
            total_in += i_tok
            total_out += o_tok
            searches += s_cnt
            cost += config.cost_usd(used_model, i_tok, o_tok, s_cnt)
            if getattr(msg, "container", None):
                container = msg.container.id
            for block in msg.content:
                if block.type == "text":
                    texts.append(block.text)
                    for c in getattr(block, "citations", None) or []:
                        url = getattr(c, "url", None)
                        if url and url.startswith("http") and url not in [s["url"] for s in sources]:
                            sources.append({"url": url, "title": getattr(c, "title", "") or url})
            if msg.stop_reason == "pause_turn":
                messages = messages + [{"role": "assistant", "content": msg.content}]
                continue
            if msg.stop_reason == "refusal":
                raise LLMError("Claude declined this request (safety refusal).")
            text = "".join(texts).strip()
            if web_search and sources:
                text += "\n\n## Sources (from web search)\n" + "\n".join(
                    f"- [{s['title']}]({s['url']})" for s in sources)
            return Result(text=text, model=used_model, input_tokens=total_in, output_tokens=total_out,
                          searches=searches, cost_usd=cost, sources=sources,
                          truncated=msg.stop_reason == "max_tokens")
        raise LLMError("The web search turn was still paused after 5 resumes.")
    except anthropic.AuthenticationError as e:
        raise LLMError("No valid Anthropic credentials. Set ANTHROPIC_API_KEY, or turn on dry-run mode.") from e
    except anthropic.RateLimitError as e:
        raise LLMError("Rate limited by the Claude API. Use Redo to try again shortly.") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise LLMError("Could not reach the Claude API.") from e


def record_usage(project_id, task_id, assignment_id, r: Result):
    db.ex("INSERT INTO usage(project_id, task_id, assignment_id, model, input_tokens, output_tokens, searches, cost_usd, created_at)"
          " VALUES (?,?,?,?,?,?,?,?,?)",
          (project_id, task_id, assignment_id, r.model, r.input_tokens, r.output_tokens, r.searches, r.cost_usd, db.now_iso()))


def project_spent(project_id: int) -> float:
    row = db.q1("SELECT COALESCE(SUM(cost_usd),0) AS s FROM usage WHERE project_id=?", (project_id,))
    return float(row["s"])


def global_spent() -> float:
    return float(db.q1("SELECT COALESCE(SUM(cost_usd),0) AS s FROM usage")["s"])


def parse_json(text: str):
    return json.loads(text)
