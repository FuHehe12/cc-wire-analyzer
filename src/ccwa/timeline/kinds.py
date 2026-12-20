# feature_ids: SEQ-01, SEQ-02
"""Sole classification rules: explicit priority, verified clients, evidence."""
import re

from ccwa.core.scope import REQUEST_KINDS
from ccwa.protocol.detect import is_message_count
from ccwa.timeline.content import parameters, parts_in, system_texts, user_parts, read_text
from ccwa.timeline.signals import dsh as dsh_signals
from ccwa.timeline.types import RequestClassification, Evidence, RULE_VERSION

# Keep the shared public enum; this table defines the single classification order.
PRIORITY = {"count_tokens": 1, "security": 2, "title": 3, "compact": 5, "subagent": 6,
            "self_prompt": 7, "hook_eval": 8, "notify_eval": 9, "other": 10, "main": 11, "quota_probe": 13}
TITLE = ("5-10 word title", "write a short title", "generate a concise title", "sentence-case title", "captures the main topic or goal of this coding session")
COMPACT = ("detailed summary of the conversation", "summary of our conversation so far", "create a summary of the conversation")
SELF_PROMPTS = ("[SUGGESTION MODE: Suggest what the user might naturally type next", "The user stepped away", "Perform a web search for the query:")
MACHINE_NOTIFICATIONS = ("[SYSTEM NOTIFICATION", "Another Claude session sent a message:")
CLIENT_TITLES = {
    "opencode": ("You are a title generator. You output ONLY a thread title. Nothing else.",
                 "You name conversations so the user can find them later in a list of past sessions."),
    "dsh": ("Create a concise title for an AI coding-assistant session from the supplied human messages.",),
}
_OPENCODE_DATE = re.compile(
    r"<system-update>\nToday's date is now: (?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) "
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) "
    r"(?:0[1-9]|[12][0-9]|3[01]) [0-9]{4}\n</system-update>"
)
DSH_REMINDERS = ("<system-reminder>\nThe following information describes your current session",
                 "<system-reminder>\nA skill is a reusable set of task-specific instructions.",
                 "<system-reminder>\nThe available skill catalog changed.")


def _is_known_claude(step):
    return step.client in {"claude", "claude_code"} and bool(step.client_version)


def _summary_instruction(parsed, reader):
    # Manual and automatic compact both keep tools. A tool result may
    # precede the instruction, but its own nested text is never a command.
    if parsed.protocol != "messages":
        return None
    parts = parts_in(parsed, "request")
    tail = next(((box, p) for box, p in reversed(parts) if box.parent_id is None), None)
    if not tail:
        return None
    box, instruction = tail
    if box.role != "user" or instruction.kind != "text":
        return None
    if any(p.kind != "tool_result" and p is not instruction for b, p in parts if b is box):
        return None
    text = read_text(instruction.payload.get("content"), reader).strip()
    if (text.startswith("CRITICAL: Respond with TEXT ONLY. Do NOT call any tools.\n\n")
            and "\n\nYour task is to create a detailed summary of the conversation so far," in text
            and text.endswith("an <analysis> block followed by a <summary> block. "
                              "Tool calls will be rejected and you will fail the task.")):
        return instruction
    return None


def classify(step, signals, context, reader):
    parsed = step.parsed
    evidence = []

    def result(kind, rule, confidence="inferred", reason=None, candidates=()):
        assert kind in REQUEST_KINDS
        return RequestClassification(kind, None if kind == "other" else kind not in {"main", "subagent"},
                                     rule, RULE_VERSION, confidence, tuple(evidence), candidates, reason)

    sessions = {s.value for s in signals if s.type == "session" and s.confidence == "reported"}
    actors = {s.value for s in signals if s.type == "actor" and s.confidence == "reported"}
    subagents = {s.value for s in signals if s.type == "subagent" and s.confidence == "reported"}
    if len(sessions) > 1 or len(actors) > 1 or len(subagents) > 1 or (actors and "false" in subagents):
        evidence.extend(Evidence("identity_conflict", (s.source_ref,)) for s in signals)
        return result("other", "identity_conflict", "unresolved", "conflicting_identity", ("main", "subagent"))
    if parsed.protocol == "messages" and parsed.request.containers and is_message_count(step.path):
        evidence.append(Evidence("count_tokens_endpoint", explanation_key="kind.count_tokens"))
        return result("count_tokens", "count_tokens_endpoint", "reported")
    if not _is_known_claude(step):
        # Other clients get explicit subagent/compact metadata from their own signals;
        # no Claude wording or tool-count heuristics leak across clients.
        compacts = [s for s in signals if s.type == "compact" and s.value == "1" and s.confidence == "reported"]
        if compacts:
            evidence.extend(Evidence("reported_compact", (s.source_ref,)) for s in compacts)
            return result("compact", "reported_compact", "reported")
        reported_children = [s for s in signals if s.type == "subagent"
                             and s.value == "true" and s.confidence == "reported"]
        if reported_children:
            evidence.extend(Evidence("reported_subagent", (s.source_ref,)) for s in reported_children)
            return result("subagent", "reported_subagent", "reported")
        parents = [s for s in signals if s.type.startswith("parent_") and s.confidence == "reported"]
        if parents:
            evidence.extend(Evidence("reported_parent", (s.source_ref,)) for s in parents)
            return result("subagent", "reported_parent", "reported")
        titles = CLIENT_TITLES.get(step.client) if step.client_version else None
        if titles and not parsed.request.tools:
            for text, refs in system_texts(parsed, reader):
                if text.partition("\n")[0] in titles:
                    evidence.append(Evidence("verified_title_declaration", refs))
                    return result("title", "verified_title_declaration")
        return result("other", "unverified_client_rules", "unresolved", "client_rules_unverified")
    texts = system_texts(parsed, reader)
    system = "\n".join(text for text, _ in texts).lower()
    evidence.extend(Evidence("system_template", refs, explanation_key="kind.system_template") for _, refs in texts)
    tools = bool(parsed.request.tools)
    params = parameters(parsed, reader)
    inputs = user_parts(parsed, context.new_input_part_ids if context else ())
    visible = [text for p in inputs if (text := input_text(step, p, reader))]
    new_text = "\n".join(visible)
    compact_text = new_text
    if not compact_text:
        tail = user_parts(parsed)[-2:]
        compact_text = "\n".join(text for p in tail if (text := input_text(step, p, reader)))
    new_refs = tuple(ref for p in inputs for ref in p.source_refs)
    if parsed.special and parsed.special.kind == "security":
        evidence.append(Evidence("security_projection", parsed.special.source_refs))
        return result("security", "verified_security_projection")
    output = params.get("/output_config")
    structured = isinstance(output, dict) and isinstance(output.get("format"), dict) and output["format"].get("type") == "json_schema"
    if not tools and (structured or any(hint in system for hint in TITLE)):
        return result("title", "cc_naming_shape" if structured else "cc_title_template")
    if "CRITICAL: Respond with TEXT ONLY." in compact_text and (instruction := _summary_instruction(parsed, reader)):
        evidence.append(Evidence("new_input_compact", instruction.source_refs))
        return result("compact", "cc_compact_template")
    if any(hint in system for hint in COMPACT) or (compact_text.lower().startswith("your task is to create a detailed summary") and "summarizing conversations" in system):
        evidence.append(Evidence("new_input_compact", new_refs))
        return result("compact", "cc_compact_template")
    if "true" in subagents:
        evidence.extend(Evidence("billing_subagent", (s.source_ref,)) for s in signals if s.type == "subagent")
        return result("subagent", "cc_billing_subagent", "reported")
    if visible and all(any(text.startswith(prefix) for prefix in SELF_PROMPTS) for text in visible):
        evidence.append(Evidence("new_input_template", new_refs))
        return result("self_prompt", "cc_new_input_template")
    if "stop-condition hook" in system and not tools:
        return result("hook_eval", "cc_hook_template")
    if "whether to notify the user" in system and not tools and new_text.startswith("Current state:"):
        return result("notify_eval", "cc_notify_template")
    if system and not tools:
        return result("other", "cc_no_tools_gate", "unresolved", "conversation_without_tools")
    if any(hint in system for hint in ("you are claude code", "you are an interactive agent")) or tools:
        return result("main", "cc_main_declaration" if system else "cc_tools_fallback")
    maximum = params.get("/max_tokens")
    if not system and not tools and new_text == "quota" and type(maximum) is int and maximum <= 1:
        return result("quota_probe", "cc_quota_shape")
    return result("other", "unclassified", "unresolved", "insufficient_evidence")


# A quoted token in the body is literal. Unquoted tag boundaries, including
# any second opening tag, must never be crossed to find a later closing tag.
_REMINDER = re.compile(
    r"""<system-reminder>(?:(?P<quote>[\x60"'])</?system-reminder>(?P=quote)"""
    r"|“</?system-reminder>”|「</?system-reminder>」|(?!</?system-reminder>)[\s\S])*</system-reminder>"
)


def input_text(step, part, reader):
    """Strip only complete non-nested reminder spans in a verified client.

    A reluctant wildcard can backtrack across a closing tag and swallow human
    text between reminders. Tempered spans cannot cross either tag boundary.
    Unknown versions and malformed/nested wrappers remain visible input.
    """
    text = read_text(part.payload.get("content"), reader).strip()
    if (step.client == "opencode" and step.client_version and step.parsed.protocol == "chat"
            and _OPENCODE_DATE.fullmatch(text)):
        # OpenCode appends the date as a separate user message after a tool result.
        boxes = step.parsed.request.containers
        if any(prev.role == "tool" and box.role == "user" and box.part_ids == (part.part_id,)
               for prev, box in zip(boxes, boxes[1:])):
            return ""
    if step.client == "dsh" and step.client_version:
        if text.startswith(DSH_REMINDERS) and _REMINDER.fullmatch(text):
            return ""
        if (text.startswith("Your final answer is delivered automatically if your parent is still online. ")
                and text.endswith("the completion notice omits your final answer; include the result and relevant evidence in that message.")
                and any(s.type == "parent_session" and s.confidence == "reported" for s in dsh_signals(step, reader))):
            return ""
    if _is_known_claude(step):
        text = _REMINDER.sub("", text).strip()
        if re.fullmatch(r"<total_tokens>(?:(?!</?total_tokens>)[\s\S])*</total_tokens>", text):
            return ""
    return text


def is_sidecar(step, part, reader):
    return bool(read_text(part.payload.get("content"), reader).strip()) and not input_text(step, part, reader)


def origin(step, new_parts, reader, signals=()):
    if any(s.confidence == "reported" and (s.type == "subagent" and s.value == "true"
           or s.type in {"parent_session", "parent_executor"}) for s in signals):
        return "machine", "reported_subagent"
    known_claude = _is_known_claude(step)
    known_other = step.client in {"opencode", "dsh"} and bool(step.client_version)
    if not known_claude and not known_other:
        return "unknown", "client_rules_unverified"
    if step.client == "dsh" and len(new_parts) >= 2 and len({p.container_id for p in new_parts}) == 1:
        notice, label = (input_text(step, p, reader) for p in new_parts[:2])
        if (re.fullmatch(r"Background subagent .+ finished and will do no further work unless you send it more\.", notice)
                and label in {"Its closing message:", "It left no closing message.",
                              "It sent you a message just before finishing, so its closing message is omitted."}):
            return "machine", "verified_client_injection"
    if known_claude:
        texts = [text for p in new_parts if (text := input_text(step, p, reader))]
        if (len(texts) == 1 and texts[0].startswith("This session is being continued from a previous conversation "
                                                   "that ran out of context. The summary below covers the earlier portion of the conversation.")
                and texts[0].endswith("Pick up the last task as if the break never happened.")):
            return "machine", "verified_client_injection"
        if any(re.search(r"</?(?:system-reminder|total_tokens)>", text) for text in texts):
            # Keep ambiguous text visible without claiming who authored it.
            # Recognizing a malformed/literal tag is not a verified injection rule.
            return "unknown", "ambiguous_client_wrapper"
        if texts and all(any(text.startswith(prefix) for prefix in SELF_PROMPTS + MACHINE_NOTIFICATIONS) for text in texts):
            return "machine", "verified_client_injection"
    return "human", "default_human"
