"""One opt-in live Gemini request against a fixed fixture; never execute generated code."""

import json
import logging
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github" / "scripts"))

from review import call_gemini_json
from testcase import DEFAULT_TESTCASE_MODEL, SYSTEM_PROMPT, TestcaseResult, testcase_failure, validate_proposals
from testcase_selection import FocusedContext


def main():
    logging.disable(logging.CRITICAL)
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        print(json.dumps({"status": "configuration_error", "reason": "GEMINI_API_KEY is required"}))
        return 2
    model = os.getenv("GEMINI_TESTCASE_MODEL", DEFAULT_TESTCASE_MODEL).strip()
    description = "For positive total, percentage(1, 4) must return 25.0."
    source = {"files": {"percentage.py": "def percentage(correct, total):\n    return correct // total * 100\n"}, "notes": []}
    focus = FocusedContext(source, [{"filename": "percentage.py", "testcase_lines": [2]}],
                           {"checks": [], "findings": [], "notes": []})
    prompt = json.dumps(focus.payload("a" * 40, "Percentage regression", description))
    usage = {"calls": []}
    try:
        result = call_gemini_json(key, prompt, SYSTEM_PROMPT, TestcaseResult, model,
                                  time.monotonic() + 60, usage=usage, attempts=1, timeout_ms=45_000)
        accepted = validate_proposals(result, focus.validation_files(), description,
                                      {"percentage.py": [{2}]}, original_description=description)
        outcome = {"status": "proposal_validated" if accepted.tests else "no_valid_proposal",
                   "accepted_proposals": len(accepted.tests), "executed": False}
    except Exception as exc:
        # Only classified metadata: no key, API payload, model code or exception text.
        classified, _ = testcase_failure(exc, model)
        outcome = {name: classified[name] for name in ("status", "reason", "http_status") if name in classified}
    outcome["calls"] = usage["calls"]
    print(json.dumps(outcome))
    return 0 if outcome["status"] == "proposal_validated" else 1


if __name__ == "__main__":
    raise SystemExit(main())
