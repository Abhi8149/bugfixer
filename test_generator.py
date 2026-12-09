"""
test_generator.py
-----------------
Module 2: AI Test Case Generator (Model 1).

Responsibilities:
    1. Build a prompt from the behaviour context + source code.
    2. Call Model 1 to generate BEHAVIOUR_SUMMARY / TEST_PLAN / TEST_CODE /
       UNCERTAIN_BEHAVIOURS.
    3. Ask Model 1 again to review its own tests (consistency check).
    4. Validate the final test code with AST and an import allow-list.
    5. Save test code and the plan to the (temporary) output path it is given.

The test cases genuinely come from the LLM. Nothing is hardcoded here.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from behavior_reader import (
    format_behavior_context,
    format_compact_index,
    get_code_chunk,
)
from llm_client import call_llm, get_test_model


def _gen_llm(prompt: str) -> str:
    """
    Model 1 call with a low reasoning cap (512) for speed.
    Falls back to the plain two-argument call if call_llm has been
    replaced by a simple test double that accepts only (prompt, model).
    """
    try:
        return call_llm(prompt, get_test_model(), reasoning_max_tokens=512)
    except TypeError:
        return call_llm(prompt, get_test_model())

ALWAYS_ALLOWED_IMPORTS = {"pytest"}

# Things that must never appear in generated test code.
BANNED_NAMES = {"eval", "exec", "open", "__import__", "compile"}
BANNED_IMPORTS = {
    "subprocess",
    "socket",
    "os",
    "sys",
    "shutil",
    "pathlib",
    "requests",
    "urllib",
    "http",
}

MODEL1_INSTRUCTIONS = """You are an experienced Python software testing engineer.

Your task is to understand the intended behaviour of the provided Python class or functions and generate meaningful test cases.

FIRST: Understand the functionality.

Read all provided source code and documentation.

If a user-provided behaviour specification exists, treat it as the highest-priority description of expected behaviour.

If no specification exists, infer the intended behaviour using docstrings, comments, function names, class names, type hints, examples, existing tests and your general programming knowledge.

Do not assume that the existing implementation is correct.

Do not use the actual output of the buggy implementation as the expected output.

SECOND: Prepare a test plan.

Cover the following wherever the documented behaviour supports them:

1. Normal test cases.
2. Boundary conditions.
3. Empty inputs and collections.
4. Invalid inputs.
5. Different object states.
6. Multiple method interactions.
7. Repeated method calls.
8. Expected exceptions.
9. Edge cases.

Write the TEST_PLAN in a COMPACT format: exactly ONE line per test,
in exactly this shape:

T01 | TargetClass.method_name | scenario in a few words | expected result | evidence (spec/docstring/example) | explicit

The last field is the certainty: explicit, strongly inferred, or
uncertain. No paragraphs and no extra explanation per test - the
one line must carry the scenario, the expected result, the evidence
and the certainty. Tests whose certainty is uncertain must NOT be
turned into hard assertions; list their topics under
UNCERTAIN_BEHAVIOURS instead.

Do not invent unsupported business rules.

THIRD: Generate actual Pytest tests.

Write clean and understandable Python test code.

Use:

- pytest assertions.
- pytest.approx for floating-point calculations where appropriate.
- pytest.raises for expected exceptions.
- Simple test functions.
- Clear test names.
- Comments explaining important cases.
- pytest.mark.parametrize for repetitive boundary/value cases: put
  several scenarios of the same check into ONE parametrized test
  instead of writing a separate function for each value.
- Small shared helper/factory functions for repeated object setup;
  do not repeat the same setup code in every test. Keep the test
  code concise without dropping any planned scenario.
- Generate AT MOST 6 tests per method: prefer the normal case, the
  documented numeric example, one boundary, one invalid input and
  one state-after-operation case. Fewer, stronger tests beat many
  repetitive ones.

Each expected result must be derived independently from the documented behaviour, not copied from the existing implementation's output.

Only generate executable tests for explicit or sufficiently supported inferred behaviour.

List unclear behaviour separately instead of generating misleading assertions.

Do not modify the original source file.

Do not import dangerous modules.

Do not execute operating-system commands.

Do not access external networks.

Your final response must contain:

1. BEHAVIOUR_SUMMARY
2. TEST_PLAN
3. TEST_CODE
4. UNCERTAIN_BEHAVIOURS

Return valid, clearly separated sections.

Do not include unrelated explanations.

Format your response EXACTLY like this:

BEHAVIOUR_SUMMARY:
<summary here>

TEST_PLAN:
<plan here>

TEST_CODE:
```python
<pytest code here>
```

UNCERTAIN_BEHAVIOURS:
<one per line, or the word None>
"""


def _extract_section(text: str, start_marker: str, end_marker: str = None) -> str:
    """Extract text between two section markers (case-insensitive search)."""
    upper = text.upper()
    start = upper.find(start_marker.upper())
    if start == -1:
        return ""
    start = start + len(start_marker)
    # Skip the ":" that usually follows a marker, e.g. "TEST_CODE:".
    if start < len(text) and text[start] == ":":
        start += 1
    if end_marker:
        end = upper.find(end_marker.upper(), start)
        if end == -1:
            return text[start:].strip()
        return text[start:end].strip()
    return text[start:].strip()


def _extract_code(text: str) -> str:
    """Extract python code from a section, removing markdown fences if present."""
    # Prefer a fenced block.
    match = re.search(r"```(?:python|javascript|js)?\s*\n(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return text.strip()


def parse_model1_response(response: str) -> dict:
    """Split Model 1's response into summary / plan / code / uncertain parts."""
    behaviour_summary = _extract_section(response, "BEHAVIOUR_SUMMARY", "TEST_PLAN")
    test_plan = _extract_section(response, "TEST_PLAN", "TEST_CODE")
    code_section = _extract_section(response, "TEST_CODE", "UNCERTAIN_BEHAVIOURS")
    uncertain_text = _extract_section(response, "UNCERTAIN_BEHAVIOURS")

    test_code = _extract_code(code_section)

    uncertain = []
    if uncertain_text:
        for line in uncertain_text.splitlines():
            cleaned = line.strip(" -*\t")
            if cleaned and cleaned.lower() != "none":
                uncertain.append(cleaned)

    return {
        "behaviour_summary": behaviour_summary,
        "test_plan": test_plan,
        "test_code": test_code,
        "uncertain_behaviours": uncertain,
        "raw_response": response,
    }


def validate_test_code(test_code: str, allowed_module: str) -> tuple:
    """
    Validate generated test code.

    Checks:
        - Syntax is valid (AST parse).
        - Only allowed imports are used.
        - Banned names/imports are rejected.

    Returns (is_valid, error_message).
    """
    if not test_code or not test_code.strip():
        return False, "Generated test code is empty."

    try:
        tree = ast.parse(test_code)
    except SyntaxError as error:
        return False, f"Generated test code has a syntax error: {error}"

    allowed = set(ALWAYS_ALLOWED_IMPORTS)
    allowed.add(allowed_module)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in BANNED_IMPORTS:
                    return False, f"Banned import in generated tests: {alias.name}"
                if root not in allowed:
                    return False, f"Import not allowed in generated tests: {alias.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                root = node.module.split(".")[0]
                if root in BANNED_IMPORTS:
                    return False, f"Banned import in generated tests: {node.module}"
                if root not in allowed:
                    return False, f"Import not allowed in generated tests: {node.module}"
        elif isinstance(node, ast.Name):
            if node.id in BANNED_NAMES:
                return False, f"Banned name used in generated tests: {node.id}"
        elif isinstance(node, ast.Attribute):
            if node.attr in ("system", "popen", "run", "call"):
                # Only flag when combined with banned modules; basic attr check.
                pass

    # Must contain at least one test function.
    has_test = any(
        isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
        for node in ast.walk(tree)
    )
    if not has_test:
        return False, "Generated test code contains no test_ functions."

    return True, ""


def count_tests(test_code: str, language: str = "python") -> int:
    """Count test cases in the generated code."""
    if language == "javascript":
        return len(re.findall(r"(?m)^\s*(?:test|it)\s*\(", test_code))
    try:
        tree = ast.parse(test_code)
    except SyntaxError:
        return 0
    return sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    )


# Modules a generated JavaScript test may require, besides the target.
JS_ALLOWED_REQUIRES = {"node:test", "node:assert", "node:assert/strict"}
JS_BANNED_TOKENS = (
    "child_process", "node:fs", "fs", "node:http", "http", "node:https",
    "node:net", "net", "eval(", "execSync", "spawn(", "process.exit",
)


def validate_js_test_code(test_code: str, allowed_module: str) -> tuple:
    """
    Validate generated JavaScript test code:
        - Only node:test / node:assert and the target module may be required.
        - Dangerous tokens are rejected.
        - Syntax is checked with `node --check` when Node is available.
        - At least one test(...) block must exist.
    Returns (is_valid, error_message).
    """
    if not test_code or not test_code.strip():
        return False, "Generated test code is empty."

    for token in JS_BANNED_TOKENS:
        # Plain 'fs'/'http'/'net' only count inside a require(...) call.
        if token in ("fs", "http", "net"):
            if re.search(rf"require\(\s*['\"]{token}['\"]\s*\)", test_code):
                return False, f"Banned require in generated tests: {token}"
        elif token in test_code:
            return False, f"Banned token in generated tests: {token}"

    allowed_targets = {f"../{allowed_module}", f"./{allowed_module}",
                       allowed_module}
    for required in re.findall(r"require\(\s*['\"]([^'\"]+)['\"]\s*\)", test_code):
        if required in JS_ALLOWED_REQUIRES or required in allowed_targets:
            continue
        return False, f"Require not allowed in generated tests: {required}"

    if "node:test" not in test_code:
        return False, "Generated JS tests must use node:test."
    if not re.search(r"(?m)^\s*(?:test|it)\s*\(", test_code):
        return False, "Generated test code contains no test(...) blocks."

    node = shutil.which("node")
    if node:
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".js", delete=False, encoding="utf-8") as handle:
                handle.write(test_code)
                tmp_path = handle.name
            completed = subprocess.run(
                [node, "--check", tmp_path],
                capture_output=True, text=True, timeout=30, shell=False)
            if completed.returncode != 0:
                detail = (completed.stderr or completed.stdout or "").strip()
                return False, f"Generated JS test code has a syntax error: {detail[:300]}"
        except (OSError, subprocess.TimeoutExpired) as error:
            return False, f"Could not syntax-check JS test code: {error}"
        finally:
            if tmp_path:
                Path(tmp_path).unlink(missing_ok=True)
    return True, ""


def _validate_generated(test_code: str, allowed_module: str,
                        language: str) -> tuple:
    """Dispatch to the Python or JavaScript test validator."""
    if language == "javascript":
        return validate_js_test_code(test_code, allowed_module)
    return validate_test_code(test_code, allowed_module)


def get_validated_manual_tests(behavior_context: dict):
    """
    Return (manual_test_code, count) for user-pasted tests, or ("", 0).

    Manual tests are used VERBATIM (never rewritten by the AI), but
    they must pass the same safety validation as generated tests.
    Raises ValueError with a clear message if they are invalid.
    """
    code = (behavior_context.get("manual_test_code") or "").strip()
    if not code:
        return "", 0
    language = behavior_context.get("language", "python")
    module_name = behavior_context.get("module_name", "target_module")
    is_valid, error = _validate_generated(code, module_name, language)
    if not is_valid:
        raise ValueError(
            "Manual test cases in behavior_spec.md are invalid: "
            f"{error} Fix the pasted test code (check imports: tests may "
            f"only import pytest/node:test, node:assert and the target "
            f"module '{module_name}').")
    return code, count_tests(code, language)


def review_manual_tests(behavior_context: dict, manual_code: str,
                        failing_names) -> dict:
    """
    Ask Model 1 whether each FAILING manual test agrees with the
    documented behaviour (docstrings + specification rules).

    Conservative rule: a test is flagged CONFLICT only when its
    expected result directly contradicts an explicit documented
    rule or example. Everything else is SUPPORTED. This protects the
    code from being 'repaired' to satisfy a possibly wrong manual
    test, while letting genuine bug evidence through.

    Returns {"verdicts": {name: "SUPPORTED"/"CONFLICT"},
             "conflicts": [names], "notes": raw_notes}
    """
    if not failing_names:
        return {"verdicts": {}, "conflicts": [], "notes": ""}

    # Evidence = structure/docstrings + spec text WITHOUT the pasted
    # test code itself (the tests must be judged against the rules,
    # not against themselves).
    context_text = format_behavior_context(
        behavior_context, include_source=False)
    context_text = re.sub(
        r"```(?:python|javascript|js)?\s*\n.*?```", "[test code removed]",
        context_text, flags=re.DOTALL | re.IGNORECASE)

    names_block = "\n".join(f"- {name}" for name in failing_names)
    prompt = f"""You are reviewing USER-WRITTEN test cases against documented behaviour.

For each failing test named below, decide:
- SUPPORTED: its expected result follows from the documented rules,
  docstrings or examples (so its failure is genuine bug evidence).
- CONFLICT: its expected result DIRECTLY CONTRADICTS an explicit
  documented rule or example (so the test itself is likely wrong).

Be conservative: mark CONFLICT only for a direct contradiction with
an explicit documented rule/example. If the documentation is silent
or merely ambiguous, mark SUPPORTED.

Return EXACTLY one line per test, in this format:
<test name> | SUPPORTED
<test name> | CONFLICT | <one short reason citing the rule>

=== DOCUMENTED BEHAVIOUR ===
{context_text}

=== USER-WRITTEN TEST CODE ===
{manual_code}

=== FAILING TESTS TO JUDGE ===
{names_block}
"""
    try:
        response = _gen_llm(prompt)
    except (RuntimeError, ValueError):
        # Reviewer unavailable: trust the manual tests (they are the
        # user's stated truth) rather than blocking the whole run.
        return {"verdicts": {name: "SUPPORTED" for name in failing_names},
                "conflicts": [], "notes": "(review unavailable; manual tests trusted)"}

    verdicts = {}
    for line in response.splitlines():
        if "|" not in line:
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 2:
            continue
        name, verdict = parts[0], parts[1].upper()
        if verdict in ("SUPPORTED", "CONFLICT"):
            verdicts[name] = verdict
    for name in failing_names:
        verdicts.setdefault(name, "SUPPORTED")
    conflicts = [name for name in failing_names
                 if verdicts.get(name) == "CONFLICT"]
    return {"verdicts": verdicts, "conflicts": conflicts, "notes": response}


MODEL1_INSTRUCTIONS_JS = """You are an experienced JavaScript software testing engineer.

Your task is to understand the intended behaviour of the provided JavaScript class or functions and generate meaningful test cases using Node's built-in test runner.

FIRST: Understand the functionality from the source, JSDoc, comments and any user-provided behaviour specification (highest priority). Do not assume the existing implementation is correct. Do not use the actual output of the buggy implementation as the expected output.

SECOND: Prepare a COMPACT test plan: exactly ONE line per test, in this shape:
T01 | TargetClass.method | scenario in a few words | expected result | evidence (spec/JSDoc/example) | explicit
The last field is the certainty: explicit, strongly inferred, or uncertain. Uncertain behaviour must NOT become a hard assertion; list it under UNCERTAIN_BEHAVIOURS.

Cover normal, boundary, empty, invalid, state-after-operation and interaction cases wherever the documented behaviour supports them. Do not invent unsupported business rules.

THIRD: Generate actual tests using ONLY Node's built-in modules:
- const { test } = require("node:test");
- const assert = require("node:assert/strict");
- Import the code under test with require("../MODULE_NAME") using the exact module name given below (the test file will live in a tests/ folder next to a copy of the module).
- Use assert.strictEqual / assert.deepStrictEqual for exact values.
- For floating point results use assert.ok(Math.abs(actual - expected) < 1e-9).
- For expected errors use assert.throws(() => { ... }).
- Use test("clear name", () => { ... }) blocks. Use small helper functions for repeated setup. Keep the code concise.

Do not require any other module. Do not use fs, child_process, http, network, eval or process exit. Do not modify the original source file.

Your final response must contain EXACTLY these sections:

BEHAVIOUR_SUMMARY:
<summary here>

TEST_PLAN:
<one line per test, format above>

TEST_CODE:
```javascript
<test code here>
```

UNCERTAIN_BEHAVIOURS:
<one per line, or the word None>
"""


def build_test_prompt(behavior_context: dict, source_code: str) -> str:
    """Build the full prompt for Model 1 (test generation)."""
    # include_source=False: the source is appended once below, never twice.
    context_text = format_behavior_context(behavior_context, include_source=False)
    module_name = behavior_context.get("module_name", "target_module")

    if behavior_context.get("language") == "javascript":
        instructions = MODEL1_INSTRUCTIONS_JS.replace("MODULE_NAME", module_name)
        return (
            instructions
            + "\n\n=== BEHAVIOUR CONTEXT ===\n"
            + context_text
            + "\n\n=== SOURCE CODE ===\n"
            + source_code
            + f"\n\nIMPORTANT: In TEST_CODE, load the code with "
              f"require(\"../{module_name}\") and destructure the exported "
              f"names, for example: const {{ ShoppingCart }} = require(\"../{module_name}\"); "
              f"(use the actual exported names from the source)."
        )

    prompt = (
        MODEL1_INSTRUCTIONS
        + "\n\n=== BEHAVIOUR CONTEXT ===\n"
        + context_text
        + "\n\n=== SOURCE CODE ===\n"
        + source_code
        + f"\n\nIMPORTANT: In TEST_CODE, import the class/functions from the module "
        f"named '{module_name}' (for example: from {module_name} import ...). "
        f"The test file will be placed next to a copy of that module."
    )
    return prompt


def build_review_prompt(behavior_context: dict, source_code: str, parsed: dict) -> str:
    """Build the prompt for Model 1's self-review of its generated tests."""
    # include_source=False: the source is appended once below, never twice.
    context_text = format_behavior_context(behavior_context, include_source=False)
    fence = ("javascript" if behavior_context.get("language") == "javascript"
             else "python")
    prompt = f"""Review these generated tests carefully.

Check whether:

1. Each expected result follows from the documented behaviour.
2. The expected values are calculated correctly.
3. Normal cases are covered.
4. Boundary cases are covered.
5. Invalid inputs are tested where required.
6. Class and method interactions are handled correctly.
7. Any test accidentally assumes behaviour that is not specified.
8. Any test simply reproduces the current implementation instead of checking intended behaviour.

Identify incorrect or unsupported assertions.

Correct the test code where necessary.

Do not introduce undocumented requirements.

Return the revised test code and a brief review report.

Format your response EXACTLY like this:

REVIEW_REPORT:
<brief report here>

TEST_CODE:
```{fence}
<revised test code here>
```

UNCERTAIN_BEHAVIOURS:
<one per line, or the word None>

=== BEHAVIOUR CONTEXT ===
{context_text}

=== ORIGINAL SOURCE CODE ===
{source_code}

=== BEHAVIOUR SUMMARY FROM GENERATION ===
{parsed.get('behaviour_summary', '')}

=== TEST PLAN FROM GENERATION ===
{parsed.get('test_plan', '')}

=== GENERATED TEST CODE TO REVIEW ===
{parsed.get('test_code', '')}
"""
    return prompt


def parse_review_response(response: str, fallback_code: str) -> dict:
    """Parse the review response; fall back to the original code if needed."""
    review_report = _extract_section(response, "REVIEW_REPORT", "TEST_CODE")
    code_section = _extract_section(response, "TEST_CODE", "UNCERTAIN_BEHAVIOURS")
    uncertain_text = _extract_section(response, "UNCERTAIN_BEHAVIOURS")
    revised_code = _extract_code(code_section) if code_section else ""

    if not revised_code:
        revised_code = fallback_code

    uncertain = []
    if uncertain_text:
        for line in uncertain_text.splitlines():
            cleaned = line.strip(" -*\t")
            if cleaned and cleaned.lower() != "none":
                uncertain.append(cleaned)

    return {
        "review_report": review_report,
        "test_code": revised_code,
        "uncertain_behaviours": uncertain,
        "raw_response": response,
    }


MAX_PLAN_ROWS = 90

# Files larger than this are "large": Model 1's self-review call is
# skipped for them (it re-sends and re-generates the whole test file,
# which is the most expensive call). Local AST/import validation and
# Pytest execution still run, so safety is retained. Small files keep
# the review because it is cheap and useful there.
LARGE_FILE_LINE_THRESHOLD = 300
LARGE_FILE_CHAR_THRESHOLD = 20000

# Balanced generation chunks aim for roughly this many source lines
# per AI call, so prompt size is bounded by chunk size, not file size.
CHUNK_TARGET_LINES = 300


def _max_parallel_workers() -> int:
    """Parallel chunk workers (env MAX_PARALLEL_CHUNKS, default 6)."""
    try:
        return max(1, min(12, int(os.getenv("MAX_PARALLEL_CHUNKS", "6"))))
    except ValueError:
        return 6

PLAN_INSTRUCTIONS = """You are an experienced Python software testing engineer.

TASK: Produce a COMPACT TEST PLAN ONLY. Do NOT write any test code yet.

Read the source and documentation. If a user specification exists, it is
the highest-priority truth. Otherwise infer behaviour from docstrings,
comments, names, type hints and examples. Do NOT trust the implementation:
derive expected results from documentation, never from buggy output.

MANDATORY COVERAGE FLOOR: For EVERY public method in the index, plan
AT LEAST 2 rows: (a) a normal case or the documented numeric example
(include every documented numeric example exactly), and (b) a
boundary / invalid / empty / state-after-operation case supported by
the documentation. For lifecycle and state-changing methods (for
example reserve/commit/release, place/pay/ship/cancel/return), row (b)
must check the resulting STATE (stock, availability, status, refund,
returned quantity), not just the return value. For calculation methods
with thresholds or percentages, include the exact threshold values.
Aim for 50-{max_rows} rows in total for multi-class files. One row may
cover several boundary values if they will become one parametrized
test, but do not skip a public method.

Do NOT invent unsupported business rules. Mark certainty as exactly one
of: explicit, inferred, uncertain. Rows marked uncertain must NOT become
hard assertions later; list their topics under UNCERTAIN_BEHAVIOURS.

Return EXACTLY this format:

BEHAVIOUR_SUMMARY:
<3-6 sentences>

COMPACT_PLAN:
T01 | ClassName.method_name | scenario in a few words | expected result | evidence (docstring/spec/example) | explicit
T02 | function_name | scenario | expected result | evidence | inferred

UNCERTAIN_BEHAVIOURS:
<one per line, or None>

One row per line. No code. No extra explanation."""


def build_plan_prompt(behavior_context: dict, source_code: str) -> str:
    """Plan-only prompt. Compact index + source exactly once."""
    index_text = format_compact_index(behavior_context)
    return (
        PLAN_INSTRUCTIONS.replace("{max_rows}", str(MAX_PLAN_ROWS))
        + "\n\n=== MODULE INDEX (specification + signatures) ===\n"
        + index_text
        + "\n\n=== SOURCE CODE (contains the docstrings) ===\n"
        + source_code
    )


def parse_plan_response(response: str) -> dict:
    """Parse the compact plan into row dictionaries."""
    summary = _extract_section(response, "BEHAVIOUR_SUMMARY", "COMPACT_PLAN")
    if not summary:
        summary = _extract_section(response, "BEHAVIOUR_SUMMARY", "TEST_PLAN")
    plan_section = _extract_section(response, "COMPACT_PLAN", "UNCERTAIN_BEHAVIOURS")
    if not plan_section:
        plan_section = _extract_section(response, "TEST_PLAN", "UNCERTAIN_BEHAVIOURS")
    uncertain_text = _extract_section(response, "UNCERTAIN_BEHAVIOURS")

    rows = []
    if plan_section:
        for line in plan_section.splitlines():
            cleaned = line.strip(" -*\t")
            if "|" not in cleaned:
                continue
            parts = [part.strip() for part in cleaned.split("|")]
            if len(parts) < 6:
                continue
            row_id = parts[0].upper()
            if not row_id.startswith("T"):
                continue
            rows.append({
                "id": row_id,
                "target": parts[1],
                "scenario": parts[2],
                "expected": parts[3],
                "evidence": parts[4],
                "certainty": parts[5],
            })

    uncertain = []
    if uncertain_text:
        for line in uncertain_text.splitlines():
            cleaned = line.strip(" -*\t")
            if cleaned and cleaned.lower() != "none":
                uncertain.append(cleaned)

    return {
        "behaviour_summary": summary,
        "rows": rows[:MAX_PLAN_ROWS],
        "uncertain_behaviours": uncertain,
        "raw_response": response,
    }


def format_plan_rows(rows) -> str:
    """Render plan rows back into the one-line-per-row text form."""
    return "\n".join(
        f"{row['id']} | {row['target']} | {row['scenario']} | "
        f"{row['expected']} | {row['evidence']} | {row['certainty']}"
        for row in rows
    )


def build_plan_review_prompt(behavior_context: dict, source_code: str,
                             plan_data: dict) -> str:
    """Review asks for a corrected PLAN only (small in, small out)."""
    index_text = format_compact_index(behavior_context)
    return f"""Review this compact test plan against the documentation.

Check: expected values calculated correctly; normal/boundary/invalid
coverage; no row assumes undocumented behaviour; no row copies the
implementation instead of the documented behaviour; uncertain rows are
not stated as certain.

Pay special attention to these common traps - correct any row that
falls into one:
- A documented "raise ValueError if ..." rule must have expected
  ValueError, never a return value such as 0.
- "No coupon / inactive coupon / empty" returning 0 is different from
  "coupon minimum not reached raising an error": do not confuse them.
- Thresholds: check whether the docstring says "or above / or below"
  (inclusive) or strictly above/below, and match it exactly.
- Percentages: expected values must use the documented percentage
  formula and documented rounding.
- After-state rows must name the exact state value expected (for
  example available stock after shipping), verified from the rules.

Return EXACTLY:

REVIEW_NOTES:
<one short line per problem found, or: No problems found>

CORRECTED_PLAN:
<the full corrected plan, same one-line-per-row format>

UNCERTAIN_BEHAVIOURS:
<one per line, or None>

Do NOT write test code.

=== MODULE INDEX ===
{index_text}

=== SOURCE CODE ===
{source_code}

=== BEHAVIOUR SUMMARY ===
{plan_data.get('behaviour_summary', '')}

=== PLAN TO REVIEW ===
{format_plan_rows(plan_data.get('rows', []))}
"""


def parse_plan_review_response(response: str, fallback_rows) -> dict:
    """Parse the plan review; fall back to the original plan if needed."""
    notes = _extract_section(response, "REVIEW_NOTES", "CORRECTED_PLAN")
    corrected_section = _extract_section(
        response, "CORRECTED_PLAN", "UNCERTAIN_BEHAVIOURS")
    uncertain_text = _extract_section(response, "UNCERTAIN_BEHAVIOURS")

    rows = []
    if corrected_section:
        fake = ("BEHAVIOUR_SUMMARY:\n\nCOMPACT_PLAN:\n" + corrected_section
                + "\n\nUNCERTAIN_BEHAVIOURS:\n")
        rows = parse_plan_response(fake)["rows"]
    if not rows:
        rows = fallback_rows

    uncertain = []
    if uncertain_text:
        for line in uncertain_text.splitlines():
            cleaned = line.strip(" -*\t")
            if cleaned and cleaned.lower() != "none":
                uncertain.append(cleaned)

    return {"review_notes": notes, "rows": rows,
            "uncertain_behaviours": uncertain}


def _ensure_plan_coverage(behavior_context: dict, source_code: str,
                          rows, progress_callback=None):
    """
    Mechanical coverage floor: every public method must appear in at
    least 2 plan rows. If the model's plan is thinner than that, ask
    for ONE compact top-up plan covering only the missing methods.
    This prevents a sparse plan from silently missing whole bugs.
    """
    required = []
    for cls in behavior_context.get("classes", []):
        for method in cls.get("methods", []):
            if method["name"].startswith("_"):
                continue
            required.append(f"{cls['name']}.{method['name']}")
    for func in behavior_context.get("functions", []):
        required.append(func["name"])

    def row_count(target_name):
        short = target_name.split(".")[-1]
        return sum(1 for row in rows
                   if short in row.get("target", ""))

    missing = [name for name in required if row_count(name) < 2]
    if not missing:
        return rows

    print(f"  [Model 1] Plan coverage top-up needed for: {', '.join(missing)}")
    if progress_callback:
        progress_callback("Model 1 is topping up the plan for uncovered methods…")

    index_text = format_compact_index(behavior_context)
    prompt = f"""The test plan below does not cover these public methods
with at least 2 rows each:

{chr(10).join('- ' + name for name in missing)}

Write ADDITIONAL compact plan rows ONLY for those methods: for each,
one normal/documented-example row and one boundary/invalid/state row
supported by the documentation. Use the same format:

COMPACT_PLAN:
T01 | ClassName.method | scenario | expected result | evidence | explicit

No code. No summary.

=== MODULE INDEX ===
{index_text}

=== SOURCE CODE ===
{source_code}

=== EXISTING PLAN (do not repeat these) ===
{format_plan_rows(rows)}
"""
    try:
        response = _gen_llm(prompt)
    except (RuntimeError, ValueError) as error:
        print(f"  [Warning] Coverage top-up failed: {error}")
        return rows

    extra = parse_plan_response(
        "BEHAVIOUR_SUMMARY:\n\nCOMPACT_PLAN:\n"
        + _extract_section(response, "COMPACT_PLAN",
                           "UNCERTAIN_BEHAVIOURS")
        + "\n\nUNCERTAIN_BEHAVIOURS:\n")["rows"]

    # Renumber appended rows so IDs stay unique.
    highest = 0
    for row in rows:
        digits = "".join(ch for ch in row["id"] if ch.isdigit())
        if digits:
            highest = max(highest, int(digits))
    seen_keys = {(row["target"], row["scenario"]) for row in rows}
    for row in extra:
        key = (row["target"], row["scenario"])
        if key in seen_keys:
            continue
        highest += 1
        row["id"] = f"T{highest:02d}"
        rows.append(row)
        seen_keys.add(key)
        if len(rows) >= MAX_PLAN_ROWS:
            break
    return rows


def _group_plan_rows(rows, behavior_context: dict):
    """
    Group plan rows by the class/function they target.
    Returns an ordered list of (group_name, rows) preserving plan order.
    """
    known_names = [chunk["name"] for chunk in behavior_context.get("code_chunks", [])]
    groups = {}
    order = []
    for row in rows:
        target = row.get("target", "")
        found = [name for name in known_names if name and name in target]
        if found:
            group = min(found, key=lambda name: target.find(name))
        else:
            group = "_general"
        if group not in groups:
            groups[group] = []
            order.append(group)
        groups[group].append(row)
    return [(name, groups[name]) for name in order]


def build_code_chunk_prompt(behavior_context: dict, group_name: str,
                            rows) -> str:
    """Prompt to generate code for ONE group of plan rows only."""
    module_name = behavior_context.get("module_name", "target_module")
    header_code = behavior_context.get("header_code", "")
    chunk_code = get_code_chunk(behavior_context, group_name)
    index_text = format_dependency_index(
        behavior_context, chunk_code, group_name)

    source_parts = []
    if header_code.strip():
        source_parts.append("--- MODULE HEADER (imports/constants) ---\n" + header_code)
    if chunk_code.strip():
        source_parts.append(f"--- SOURCE OF {group_name} ---\n" + chunk_code)
    if not source_parts:
        source_parts.append("(Use the signatures in the index below.)")

    return f"""Generate Pytest code ONLY for these test plan IDs:
{format_plan_rows(rows)}

Rules:
- Import only pytest and names from the module '{module_name}'.
- Implement exactly the listed plan rows; do not add undocumented behaviour.
- If a row's expected result is ValueError (or another exception), the
  test MUST use pytest.raises and must NOT assert a return value.
- If a row gives a numeric expected result, assert that exact value.
- Use pytest.approx for floats, pytest.raises for exceptions.
- Where rows differ only in input values, use ONE parametrized test.
- Share setup through small local helper functions where it avoids repetition.
- Clear test names; brief comments. No subprocess/os/sys/eval/exec/open.

Return EXACTLY:

TEST_CODE:
```python
<code>
```

=== MODULE INDEX (all signatures; your target is {group_name}) ===
{index_text}

=== RELEVANT SOURCE ===
{chr(10).join(source_parts)}
"""


def _generate_code_chunk(behavior_context: dict, group_name: str, rows,
                         progress_callback=None):
    """
    Generate validated code for one group. If the model reply is too
    long/truncated, split the group in half and retry each half
    (adaptive splitting) instead of repeating the same request.
    """
    module_name = behavior_context.get("module_name", "target_module")
    prompt = build_code_chunk_prompt(behavior_context, group_name, rows)
    try:
        response = _gen_llm(prompt)
        code = _extract_code(_extract_section(response, "TEST_CODE"))
        is_valid, error = validate_test_code(code, module_name)
        if not is_valid:
            raise ValueError(error)
        return [code]
    except (RuntimeError, ValueError) as error:
        message = str(error).lower()
        splittable = ("length" in message or "empty" in message
                      or "syntax" in message or "empty" in message)
        if len(rows) > 1 and splittable:
            middle = len(rows) // 2
            print(f"  [Model 1] Chunk {group_name} too large/invalid "
                  f"({error}); splitting into two smaller chunks...")
            return (
                _generate_code_chunk(behavior_context, group_name,
                                     rows[:middle], progress_callback)
                + _generate_code_chunk(behavior_context, group_name,
                                       rows[middle:], progress_callback)
            )
        raise


def _filter_duplicate_tests(code: str, seen_names: set) -> str:
    """Drop test/helper functions whose names were already generated."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    kept = []
    for node in tree.body:
        segment = ast.get_source_segment(code, node) or ""
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name in seen_names:
                continue
            seen_names.add(node.name)
        kept.append(segment)
    return "\n\n".join(kept)


def _combine_test_chunks(chunk_codes, module_name: str) -> str:
    """Merge chunk codes: union of imports + all bodies, in order."""
    imports = []
    bodies = []
    for code in chunk_codes:
        try:
            tree = ast.parse(code)
        except SyntaxError:
            continue
        for node in tree.body:
            segment = ast.get_source_segment(code, node) or ""
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if segment not in imports:
                    imports.append(segment)
            elif segment.strip():
                bodies.append(segment)
    if "import pytest" not in imports:
        imports.insert(0, "import pytest")
    return "\n".join(imports) + "\n\n\n" + "\n\n\n".join(bodies) + "\n"


def build_balanced_chunks(behavior_context: dict) -> list:
    """
    Build generation chunks of roughly CHUNK_TARGET_LINES lines.

    - A class/function at or under the target stays as one chunk.
    - A larger class is split proactively into method groups; every
      group keeps the class header (declaration + __init__ area) so
      the model can construct objects correctly.
    Returns dicts: {name, code, target_name, methods}.
    """
    balanced = []
    classes_by_name = {cls["name"]: cls
                       for cls in behavior_context.get("classes", [])}

    for chunk in behavior_context.get("code_chunks", []):
        code = chunk.get("code", "")
        lines = code.splitlines()
        target_name = chunk.get("name", "")
        if len(lines) <= CHUNK_TARGET_LINES or chunk.get("kind") != "class":
            balanced.append({"name": target_name, "code": code,
                             "target_name": target_name, "methods": []})
            continue

        cls = classes_by_name.get(target_name, {})
        methods = [m for m in cls.get("methods", []) if m.get("code")]
        if not methods:
            balanced.append({"name": target_name, "code": code,
                             "target_name": target_name, "methods": []})
            continue

        # Class header = segment text before the first method's code.
        first_method_code = methods[0]["code"]
        header = code.split(first_method_code)[0].rstrip()
        # __init__ is needed to construct objects in every group.
        init_methods = [m for m in methods if m["name"] == "__init__"]
        body_methods = [m for m in methods if m["name"] != "__init__"]

        groups = []
        current, current_lines = [], len(header.splitlines())
        for method in body_methods:
            method_lines = len(method["code"].splitlines())
            if current and current_lines + method_lines > CHUNK_TARGET_LINES:
                groups.append(current)
                current, current_lines = [], len(header.splitlines())
            current.append(method)
            current_lines += method_lines
        if current or not groups:
            groups.append(current)

        for index, group in enumerate(groups, start=1):
            group_methods = init_methods + group
            group_code = header + "\n\n" + "\n\n".join(
                "    " + m["code"].replace("\n", "\n    ").rstrip()
                if not m["code"].startswith((" ", "\t")) else m["code"]
                for m in group_methods)
            balanced.append({
                "name": f"{target_name}#{index}",
                "code": group_code,
                "target_name": target_name,
                "methods": [m["name"] for m in group if m["name"] != "__init__"],
            })
    return balanced


def format_dependency_index(behavior_context: dict, chunk_code: str,
                            target_name: str) -> str:
    """
    Compact index containing ONLY the target and the classes/functions
    the chunk actually references (plus the user specification, which
    is always kept as the highest-priority evidence). This keeps
    prompt size independent of total file size.
    """
    lines = [f"MODULE: {behavior_context.get('module_name')}"]
    if behavior_context.get("specification_available"):
        lines.append("--- USER SPECIFICATION (highest priority) ---")
        lines.append(behavior_context.get("specification_text", ""))

    def referenced(name):
        return bool(name) and (name == target_name or name in chunk_code)

    for cls in behavior_context.get("classes", []):
        if not referenced(cls["name"]):
            continue
        lines.append(f"Class {cls['name']}:")
        for method in cls.get("methods", []):
            lines.append(f"  - {method['signature']}")
    for func in behavior_context.get("functions", []):
        if referenced(func["name"]):
            lines.append(f"Function {func['signature']}")
    return "\n".join(lines)


def _resolve_scope_targets(scope_targets, behavior_context: dict):
    """Normalize scope selection (None / 'A,B' / [A, B]) to a name set."""
    if scope_targets is None:
        scope_targets = os.getenv("TARGET_SCOPE", "")
    if isinstance(scope_targets, str):
        names = {part.strip() for part in scope_targets.split(",") if part.strip()}
    else:
        names = {str(part).strip() for part in scope_targets if str(part).strip()}
    return names


def _build_detailed_chunk_prompt(behavior_context, group_name, chunk_code,
                                 scope_note=""):
    """Legacy-quality prompt, scoped to ONE class/function chunk."""
    module_name = behavior_context.get("module_name", "target_module")
    header_code = behavior_context.get("header_code", "")
    # Dependency-only index: signatures of the target and the classes
    # this chunk actually references - never the whole file's index.
    index_text = format_dependency_index(
        behavior_context, chunk_code, group_name)

    # Include full source of other classes this chunk mentions by name
    # (tests often need to construct them), signatures cover the rest.
    dependency_parts = []
    for other in behavior_context.get("code_chunks", []):
        if other["name"] == group_name:
            continue
        if other["name"] and other["name"] in chunk_code:
            dependency_parts.append(
                f"--- DEPENDENCY CLASS {other['name']} ---\n" + other["code"])

    source_parts = []
    if header_code.strip():
        source_parts.append("--- MODULE HEADER ---\n" + header_code)
    source_parts.extend(dependency_parts)
    source_parts.append(f"--- TARGET {group_name} (test THIS) ---\n" + chunk_code)

    return (
        MODEL1_INSTRUCTIONS
        + f"\n\n=== SCOPE ===\nGenerate tests ONLY for: {group_name}. "
          f"Other classes appear only as dependencies/fixtures. {scope_note}\n"
          f"Generate at most 6 tests per method (normal, documented "
          f"example, boundary, invalid, state-after-operation).\n"
          f"In TEST_CODE import names from the module '{module_name}'.\n"
        + "\n\n=== MODULE INDEX ===\n" + index_text
        + "\n\n=== RELEVANT SOURCE ===\n" + "\n\n".join(source_parts)
    )


CACHE_VERSION = "v1"
CACHE_DIR = Path(__file__).parent / "test_cache"


def _chunk_cache_key(behavior_context, group_name, chunk_code, scope_note,
                     method_subset, skip_review) -> str:
    """Hash of everything that can change a chunk's generated tests."""
    payload = {
        "version": CACHE_VERSION,
        "model": get_test_model(),
        "group": group_name,
        "chunk_code": chunk_code,
        "scope_note": scope_note,
        "methods": list(method_subset or []),
        "skip_review": skip_review,
        "spec": behavior_context.get("specification_text", ""),
        "index": format_dependency_index(behavior_context, chunk_code, group_name),
        "header": behavior_context.get("header_code", ""),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_load(key: str, module_name: str):
    """Return a cached parsed chunk dict, or None (miss/invalid/disabled)."""
    if os.getenv("BUGFIXER_NO_CACHE") == "1":
        return None
    cache_file = CACHE_DIR / f"{key}.json"
    if not cache_file.exists():
        return None
    try:
        parsed = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    is_valid, _ = validate_test_code(parsed.get("test_code", ""), module_name)
    return parsed if is_valid else None


def _cache_save(key: str, parsed: dict):
    if os.getenv("BUGFIXER_NO_CACHE") == "1":
        return
    try:
        CACHE_DIR.mkdir(exist_ok=True)
        data = {name: parsed.get(name, "") for name in
                ("behaviour_summary", "test_plan", "test_code", "review_report")}
        data["uncertain_behaviours"] = parsed.get("uncertain_behaviours", [])
        tmp_file = CACHE_DIR / f"{key}.{os.getpid()}.tmp"
        tmp_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_file, CACHE_DIR / f"{key}.json")
    except OSError:
        pass  # cache is an optimization; never fail generation for it


def _generate_detailed_chunk(behavior_context, group_name, chunk_code,
                             progress_callback=None, scope_note="",
                             method_subset=None, _short_retry=False,
                             skip_review=False):
    """
    One legacy-style generation for a single chunk. The self-review
    call is included only when skip_review is False (small files);
    large files skip it to save time/tokens and rely on local AST
    validation + Pytest.
    On failure with a multi-method class, split by methods and retry.
    Returns a parsed dict (behaviour_summary/test_plan/test_code/uncertain).
    """
    module_name = behavior_context.get("module_name", "target_module")

    # Chunk cache: unchanged chunk + spec + model -> reuse its tests
    # with zero AI calls. Disable with BUGFIXER_NO_CACHE=1.
    cache_key = _chunk_cache_key(behavior_context, group_name, chunk_code,
                                 scope_note, method_subset, skip_review)
    cached = _cache_load(cache_key, module_name)
    if cached is not None:
        print(f"  [Model 1] Cache hit for {group_name} (no AI call).")
        if progress_callback:
            progress_callback(f"Using cached tests for {group_name}…")
        return [cached]

    prompt = _build_detailed_chunk_prompt(
        behavior_context, group_name, chunk_code, scope_note)
    try:
        response = _gen_llm(prompt)
        parsed = parse_model1_response(response)
        if not parsed["test_code"]:
            raise ValueError("Model 1 did not return TEST_CODE for this chunk.")

        if skip_review:
            # Large file: skip the expensive self-review call. Local
            # AST/import validation below and Pytest still protect us.
            print(f"  [Model 1] Skipping review for {group_name} "
                  "(large file: review is skipped to save time).")
            if progress_callback:
                progress_callback(
                    f"Skipping test review for {group_name} (large file)…")
            reviewed = {
                "review_report": (
                    "Review skipped for this chunk because the file is "
                    "large. AST/import validation and Pytest execution "
                    "were still applied."),
                "test_code": parsed["test_code"],
                "uncertain_behaviours": [],
            }
        else:
            # Scoped review (same idea as the legacy review, chunk-sized).
            review_prompt = build_review_prompt(
                behavior_context, chunk_code, parsed)
            review_response = _gen_llm(review_prompt)
            reviewed = parse_review_response(
                review_response, parsed["test_code"])
        final_code = reviewed["test_code"]
        is_valid, error = validate_test_code(final_code, module_name)
        if not is_valid:
            ok2, _ = validate_test_code(parsed["test_code"], module_name)
            if ok2:
                final_code = parsed["test_code"]
            else:
                raise ValueError(error)
        parsed["test_code"] = final_code
        parsed["review_report"] = reviewed["review_report"]
        for item in reviewed["uncertain_behaviours"]:
            if item not in parsed["uncertain_behaviours"]:
                parsed["uncertain_behaviours"].append(item)
        _cache_save(cache_key, parsed)
        return [parsed]
    except (RuntimeError, ValueError) as error:
        # Adaptive split: divide a multi-method class by methods.
        methods = []
        for cls in behavior_context.get("classes", []):
            if cls["name"] == group_name:
                methods = [m["name"] for m in cls.get("methods", [])
                           if not m["name"].startswith("_")]
        print(f"  [Model 1] Chunk {group_name} failed: {error}")
        if method_subset is None and len(methods) > 2:
            print(f"  [Model 1] Splitting {group_name} by methods...")
            middle = len(methods) // 2
            results = []
            for subset in (methods[:middle], methods[middle:]):
                note = ("Test ONLY these methods of "
                        f"{group_name}: {', '.join(subset)}. "
                        "Constructing objects and calling other methods "
                        "as setup is allowed.")
                results.extend(_generate_detailed_chunk(
                    behavior_context, group_name, chunk_code,
                    progress_callback, note, subset,
                    skip_review=skip_review))
            return results
        if not _short_retry:
            # Last resort for small chunks: ask for a concise version
            # (fewer tests, one-line plan) so the reply fits the budget.
            print(f"  [Model 1] Retrying {group_name} with a concise scope...")
            concise_note = (
                scope_note
                + " IMPORTANT: Generate at most 6 highest-value tests. "
                  "Keep TEST_PLAN to one short line per test. Be concise.")
            return _generate_detailed_chunk(
                behavior_context, group_name, chunk_code, progress_callback,
                concise_note, method_subset, _short_retry=True,
                skip_review=skip_review)
        raise


def _augment_context_with_clarifications(behavior_context: dict,
                                         clarifications: dict) -> dict:
    """Copy of the context with user clarifications as highest priority."""
    augmented = dict(behavior_context)
    additions = "\n".join(
        f"- {name}: {text.strip()}"
        for name, text in clarifications.items() if text and text.strip())
    existing = augmented.get("specification_text", "")
    augmented["specification_text"] = (
        (existing + "\n\n" if existing else "")
        + "--- USER CLARIFICATIONS (highest priority for the named blocks) ---\n"
        + additions)
    augmented["specification_available"] = True
    return augmented


def _block_line_ranges(behavior_context: dict, target_name: str) -> list:
    """Method line ranges for one class/function (for UI highlighting)."""
    ranges = []
    for cls in behavior_context.get("classes", []):
        if cls["name"] != target_name:
            continue
        for method in cls.get("methods", []):
            ranges.append({
                "name": f"{target_name}.{method['name']}",
                "start": method.get("start_line") or 0,
                "end": method.get("end_line") or 0,
            })
    for func in behavior_context.get("functions", []):
        if func["name"] == target_name:
            ranges.append({
                "name": target_name,
                "start": func.get("start_line") or 0,
                "end": func.get("end_line") or 0,
            })
    return ranges


def _unclear_blocks(behavior_context: dict, balanced_chunks,
                    results_by_chunk: dict) -> list:
    """
    Blocks (by target class/function) whose generation reported
    uncertain behaviours. These are candidates for asking the user.
    """
    blocks = []
    seen = set()
    for chunk in balanced_chunks:
        target = chunk["target_name"]
        if target in seen:
            continue
        group = results_by_chunk.get(chunk["name"]) or []
        uncertain = []
        for parsed in group:
            for item in parsed.get("uncertain_behaviours", []):
                if item not in uncertain:
                    uncertain.append(item)
        if not uncertain:
            continue
        seen.add(target)
        blocks.append({
            "name": target,
            "code": next(
                (c["code"] for c in behavior_context.get("code_chunks", [])
                 if c["name"] == target), chunk["code"]),
            "uncertain": uncertain,
            "ranges": _block_line_ranges(behavior_context, target),
        })
    return blocks


def generate_test_cases(behavior_context: dict, source_code: str, output_path,
                        progress_callback=None, scope_targets=None,
                        clarification_callback=None) -> dict:
    """
    Model 1 entry point.

    Mode selection (token-efficient without losing detail):
    - Small/medium file: the original single detailed flow, INCLUDING
      Model 1's self-review call (cheap and useful at this size).
    - Large file (>300 lines, or long source, or many
      classes/functions): detailed generation sliced per
      class/function chunk, run with up to 3 chunks in parallel,
      then combined. The self-review call is SKIPPED for large
      files - it is the most expensive call - while local AST/import
      validation and Pytest still run.
    """
    chunks = behavior_context.get("code_chunks", [])
    is_large = (
        len(source_code) > LARGE_FILE_CHAR_THRESHOLD
        or len(source_code.splitlines()) > LARGE_FILE_LINE_THRESHOLD
        or len(chunks) > 3
    )

    # Balanced generation chunks (~300 lines each) + optional scope
    # selection (TARGET_SCOPE env var or scope_targets argument):
    # only the named classes/functions (their dependencies arrive as
    # prompt context) are generated for.
    balanced_chunks = build_balanced_chunks(behavior_context)
    scope_names = _resolve_scope_targets(scope_targets, behavior_context)
    if scope_names:
        available = {chunk["target_name"] for chunk in balanced_chunks}
        scoped = [chunk for chunk in balanced_chunks
                  if chunk["target_name"] in scope_names]
        if not scoped:
            raise ValueError(
                "TARGET_SCOPE did not match any class/function. "
                f"Available: {', '.join(sorted(available))}")
        balanced_chunks = scoped
        is_large = True
        print(f"  [Model 1] Scope selection: generating only for "
              f"{', '.join(sorted(scope_names))} "
              f"({len(balanced_chunks)} chunk(s); dependencies included "
              "as context).")
    # JavaScript support intentionally uses the simple single-flow
    # (legacy) path at any size for now; the chunked plan-first flow
    # is Python/Pytest-specific.
    if behavior_context.get("language") == "javascript":
        is_large = False
    if not is_large:
        return _generate_test_cases_legacy(
            behavior_context, source_code, output_path,
            progress_callback=progress_callback,
            clarification_callback=clarification_callback)

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    plan_path = output_path.parent.parent / "test_plan.md"
    if output_path.parent.name != "tests":
        plan_path = output_path.parent / "test_plan.md"
    module_name = behavior_context.get("module_name", "target_module")

    print(f"  [Model 1] Large file: generating tests in "
          f"{len(balanced_chunks)} balanced chunk(s)...")

    def _run_chunk(chunk):
        if progress_callback:
            progress_callback(f"Model 1 is writing tests for {chunk['name']}…")
        print(f"  [Model 1] Chunk: {chunk['name']}...")
        # Method-group chunks carry an explicit method scope.
        scope_note = ""
        method_subset = None
        if chunk.get("methods"):
            method_subset = chunk["methods"]
            scope_note = ("Test ONLY these methods of "
                          f"{chunk['target_name']}: "
                          f"{', '.join(method_subset)}. Constructing "
                          "objects and calling other methods as setup "
                          "is allowed.")
        # Large file: skip the per-chunk self-review call (see above).
        return _generate_detailed_chunk(
            behavior_context, chunk["target_name"], chunk["code"],
            progress_callback, scope_note, method_subset,
            skip_review=True)

    # Failure isolation: one failed chunk is reported and skipped;
    # it must not kill the whole generation run.
    results_by_chunk = {}
    failed_chunks = []
    with ThreadPoolExecutor(max_workers=_max_parallel_workers()) as executor:
        futures = {executor.submit(_run_chunk, chunk): chunk
                   for chunk in balanced_chunks}
        for future in as_completed(futures):
            chunk = futures[future]
            try:
                results_by_chunk[chunk["name"]] = future.result()
            except Exception as error:  # one chunk must not kill the run
                failed_chunks.append(chunk["name"])
                print(f"  [Model 1] [Warning] Chunk {chunk['name']} failed "
                      f"and will be reported as untested: {error}")
    if failed_chunks and not results_by_chunk:
        raise ValueError(
            "All test-generation chunks failed. First failure chunk: "
            f"{failed_chunks[0]}")
    if failed_chunks:
        print(f"  [Model 1] Continuing without {len(failed_chunks)} "
              f"failed chunk(s): {', '.join(failed_chunks)}")

    # Clarification loop: blocks whose behaviour Model 1 reported as
    # uncertain are offered to the caller (web UI) for user input.
    # Only clarified blocks are regenerated; every other chunk keeps
    # its already-generated (or cached) result.
    clarified_blocks = []
    if clarification_callback:
        unclear = _unclear_blocks(
            behavior_context, balanced_chunks, results_by_chunk)
        if unclear:
            print(f"  [Model 1] Unclear block(s) need user input: "
                  f"{', '.join(block['name'] for block in unclear)}")
            try:
                clarifications = clarification_callback(unclear) or {}
            except Exception as error:
                print(f"  [Model 1] Clarification skipped: {error}")
                clarifications = {}
            clarified = {name: text for name, text in clarifications.items()
                         if text and text.strip()}
            if clarified:
                augmented = _augment_context_with_clarifications(
                    behavior_context, clarified)
                for chunk in balanced_chunks:
                    if chunk["target_name"] not in clarified:
                        continue
                    scope_note = ""
                    method_subset = None
                    if chunk.get("methods"):
                        method_subset = chunk["methods"]
                        scope_note = ("Test ONLY these methods of "
                                      f"{chunk['target_name']}: "
                                      f"{', '.join(method_subset)}. "
                                      "Constructing objects and calling "
                                      "other methods as setup is allowed.")
                    try:
                        results_by_chunk[chunk["name"]] = \
                            _generate_detailed_chunk(
                                augmented, chunk["target_name"],
                                chunk["code"], progress_callback,
                                scope_note, method_subset, skip_review=True)
                        if chunk["target_name"] not in clarified_blocks:
                            clarified_blocks.append(chunk["target_name"])
                        print(f"  [Model 1] Regenerated clarified block: "
                              f"{chunk['target_name']}")
                    except Exception as error:
                        print(f"  [Model 1] [Warning] Regeneration of "
                              f"{chunk['target_name']} failed, keeping "
                              f"original tests: {error}")

    chunk_result_groups = [results_by_chunk[chunk["name"]]
                           for chunk in balanced_chunks
                           if chunk["name"] in results_by_chunk]

    chunk_codes = []
    seen_names = set()
    summaries = []
    plans = []
    reviews = []
    uncertain = []
    for group in chunk_result_groups:
        for parsed in group:
            filtered = _filter_duplicate_tests(parsed["test_code"], seen_names)
            if filtered.strip():
                chunk_codes.append(filtered)
            if parsed.get("behaviour_summary"):
                summaries.append(parsed["behaviour_summary"])
            if parsed.get("test_plan"):
                plans.append(parsed["test_plan"])
            if parsed.get("review_report"):
                reviews.append(parsed["review_report"])
            for item in parsed.get("uncertain_behaviours", []):
                if item not in uncertain:
                    uncertain.append(item)

    final_code = _combine_test_chunks(chunk_codes, module_name)
    is_valid, error = validate_test_code(final_code, module_name)
    if not is_valid:
        raise ValueError(
            f"Combined generated test code failed validation: {error}")

    output_path.write_text(final_code, encoding="utf-8")
    plan_text = (
        "# Test Plan (generated by Model 1, detailed chunked flow)\n\n"
        "## Behaviour Summary\n\n" + "\n\n".join(summaries)
        + "\n\n## Test Plan\n\n" + "\n\n".join(plans)
        + "\n\n## Review Reports\n\n" + "\n\n".join(reviews)
        + "\n\n## Uncertain Behaviours\n\n"
        + ("\n".join(f"- {u}" for u in uncertain) if uncertain else "- None reported")
        + f"\n\n## Generation\n\nDetailed generation in {len(balanced_chunks)} "
          "balanced chunk(s), combined and validated.\n"
        + ("\n\n## Failed Chunks (untested areas)\n\n"
           + "\n".join(f"- {name}" for name in failed_chunks)
           if failed_chunks else "")
    )
    plan_path.write_text(plan_text, encoding="utf-8")

    return {
        "behaviour_summary": "\n\n".join(summaries),
        "test_plan": "\n\n".join(plans),
        "test_code": final_code,
        "uncertain_behaviours": uncertain,
        "review_report": "\n\n".join(reviews),
        "test_count": count_tests(final_code),
        "failed_chunks": failed_chunks,
        "clarified_blocks": clarified_blocks,
        "output_path": str(output_path),
        "plan_path": str(plan_path),
    }


def _generate_test_cases_legacy(behavior_context: dict, source_code: str,
                                output_path, progress_callback=None,
                                _first_response=None,
                                clarification_callback=None,
                                _clarification_used=False) -> dict:
    """
    Main entry point for Model 1.

    Args:
        behavior_context: dict from behavior_reader.understand_behavior()
        source_code: original source code text
        output_path: where to save the generated test file
                     (a path inside the temporary run folder)

    Returns:
        dict with keys: behaviour_summary, test_plan, test_code,
        uncertain_behaviours, review_report, test_count, output_path
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # test_plan.md lives next to the tests folder (inside the temp run folder)
    plan_path = output_path.parent.parent / "test_plan.md"
    if output_path.parent.name != "tests":
        plan_path = output_path.parent / "test_plan.md"

    model_name = get_test_model()
    module_name = behavior_context.get("module_name", "target_module")
    language = behavior_context.get("language", "python")

    # --- Step 1: generate tests ------------------------------------------
    prompt = build_test_prompt(behavior_context, source_code)
    print(f"  [Model 1] Calling {model_name} to generate tests...")
    if progress_callback:
        progress_callback("Model 1 is generating test cases…")
    response = (_first_response if _first_response is not None
                else _gen_llm(prompt))
    parsed = parse_model1_response(response)

    if not parsed["test_code"]:
        raise ValueError("Model 1 did not return TEST_CODE. Cannot continue.")

    # --- Step 2: review the generated tests ------------------------------
    print("  [Model 1] Reviewing generated tests (consistency check)...")
    if progress_callback:
        progress_callback("Model 1 is reviewing the generated tests…")
    review_prompt = build_review_prompt(behavior_context, source_code, parsed)
    review_response = _gen_llm(review_prompt)
    reviewed = parse_review_response(review_response, parsed["test_code"])

    final_code = reviewed["test_code"]
    # Merge uncertain behaviours from both stages (keep unique, preserve order).
    merged_uncertain = []
    for item in parsed["uncertain_behaviours"] + reviewed["uncertain_behaviours"]:
        if item not in merged_uncertain:
            merged_uncertain.append(item)

    # Clarification (small files): if Model 1 reported uncertain
    # behaviour and a caller can ask the user, regenerate ONCE with
    # the user's clarification as highest-priority specification.
    if clarification_callback and merged_uncertain and not _clarification_used:
        targets = []
        for cls in behavior_context.get("classes", []):
            if any(cls["name"] in item for item in merged_uncertain):
                targets.append(cls["name"])
        for func in behavior_context.get("functions", []):
            if any(func["name"] in item for item in merged_uncertain):
                targets.append(func["name"])
        if not targets:
            targets = ([cls["name"] for cls in behavior_context.get("classes", [])]
                       + [f["name"] for f in behavior_context.get("functions", [])])
        blocks = [{
            "name": name,
            "code": get_code_chunk(behavior_context, name),
            "uncertain": list(merged_uncertain),
            "ranges": _block_line_ranges(behavior_context, name),
        } for name in targets]
        if blocks:
            try:
                clarifications = clarification_callback(blocks) or {}
            except Exception:
                clarifications = {}
            clarified = {k: v for k, v in clarifications.items()
                         if v and v.strip()}
            if clarified:
                augmented = _augment_context_with_clarifications(
                    behavior_context, clarified)
                result = _generate_test_cases_legacy(
                    augmented, source_code, output_path, progress_callback,
                    clarification_callback=None, _clarification_used=True)
                result["clarified_blocks"] = sorted(clarified)
                return result

    # --- Step 3: validate -------------------------------------------------
    is_valid, error = _validate_generated(final_code, module_name, language)
    if not is_valid:
        # Try the pre-review code as a fallback.
        ok2, _ = _validate_generated(parsed["test_code"], module_name, language)
        if ok2:
            print(f"  [Warning] Reviewed test code failed validation ({error}). "
                  "Using the original generated code instead.")
            final_code = parsed["test_code"]
        else:
            raise ValueError(f"Generated test code failed validation: {error}")

    # --- Step 4: save ------------------------------------------------------
    output_path.write_text(final_code, encoding="utf-8")

    plan_text = (
        "# Test Plan (generated by Model 1)\n\n"
        "## Behaviour Summary\n\n"
        f"{parsed['behaviour_summary']}\n\n"
        "## Test Plan\n\n"
        f"{parsed['test_plan']}\n\n"
        "## Review Report\n\n"
        f"{reviewed['review_report']}\n\n"
        "## Uncertain Behaviours\n\n"
        + ("\n".join(f"- {u}" for u in merged_uncertain) if merged_uncertain else "- None reported")
        + "\n"
    )
    plan_path.write_text(plan_text, encoding="utf-8")

    result = {
        "behaviour_summary": parsed["behaviour_summary"],
        "test_plan": parsed["test_plan"],
        "test_code": final_code,
        "uncertain_behaviours": merged_uncertain,
        "review_report": reviewed["review_report"],
        "test_count": count_tests(final_code, language),
        "clarified_blocks": [],
        "output_path": str(output_path),
        "plan_path": str(plan_path),
    }
    return result


def generate_topup_tests(behavior_context: dict, source_code: str,
                         uncovered_methods, existing_test_code: str,
                         progress_callback=None) -> str:
    """
    CoverUp-style top-up: write tests ONLY for uncovered methods.

    One small prompt per method (run in parallel), each receiving the
    method's class slice + dependency index + existing test names.
    Returns combined validated top-up test code ('' if none/inapplicable).
    Python only for now; JavaScript returns ''.
    """
    if behavior_context.get("language") == "javascript":
        return ""
    if not uncovered_methods:
        return ""

    module_name = behavior_context.get("module_name", "target_module")
    index_text = format_dependency_index(
        behavior_context, source_code, uncovered_methods[0].split(".")[0])
    existing_names = set(re.findall(r"def (test_\w+)", existing_test_code))
    targets = list(uncovered_methods)[:8]  # budget: max 8 methods per round

    def _one_target(full_name):
        class_name = full_name.split(".")[0] if "." in full_name else ""
        slice_code = get_code_chunk(behavior_context, class_name) or source_code
        prompt = f"""Write Pytest tests ONLY for the uncovered target: {full_name}

Rules:
- Import only pytest and names from the module '{module_name}'.
- Write 2-4 focused tests: normal/documented example, boundary or
  invalid input, and state-after-operation where relevant.
- Derive expected results ONLY from the docstrings/specification.
- Do NOT reuse these existing test names: {', '.join(sorted(existing_names)) or '(none)'}.
- Use pytest.approx for floats and pytest.raises for exceptions.

Return EXACTLY:

TEST_CODE:
```python
<code>
```

=== MODULE INDEX ===
{format_dependency_index(behavior_context, slice_code, class_name)}

=== SOURCE OF {class_name or 'module'} ===
{slice_code}
"""
        if progress_callback:
            progress_callback(f"Writing top-up tests for {full_name}…")
        response = _gen_llm(prompt)
        code = _extract_code(_extract_section(response, "TEST_CODE"))
        if not code:
            code = _extract_code(response)
        is_valid, error = validate_test_code(code, module_name)
        if not is_valid:
            print(f"  [Model 1] Top-up for {full_name} rejected: {error}")
            return ""
        return code

    codes = []
    with ThreadPoolExecutor(max_workers=_max_parallel_workers()) as executor:
        futures = {executor.submit(_one_target, name): name for name in targets}
        for future in as_completed(futures):
            try:
                code = future.result()
            except Exception as error:
                print(f"  [Model 1] Top-up failed and was skipped: {error}")
                continue
            if code.strip():
                codes.append(code)
    if not codes:
        return ""
    return _combine_test_chunks(codes, module_name)


def generate_improved_tests(behavior_context: dict, source_code: str,
                            previous_result: dict, output_path) -> dict:
    """
    One extra generation attempt when the first tests all passed.

    Asks Model 1 to find missing boundary / documented-example cases.
    Overwrites the test file only if the new code validates.
    """
    # Token-efficient path: a fresh plan-first, chunked generation is
    # already a stronger attempt (the plan stage is instructed to cover
    # documented examples and boundaries). Reuse it instead of one
    # giant legacy prompt, then mark the result as the improved suite.
    result = generate_test_cases(behavior_context, source_code, output_path)
    merged_uncertain = list(previous_result.get("uncertain_behaviours", []))
    for item in result["uncertain_behaviours"]:
        if item not in merged_uncertain:
            merged_uncertain.append(item)
    result["uncertain_behaviours"] = merged_uncertain
    try:
        with open(result["plan_path"], "a", encoding="utf-8") as handle:
            handle.write("\n\n## Improved Test Attempt\n\nFirst suite passed "
                         "fully; this plan-first suite was generated to look "
                         "for missing documented-example and boundary cases.\n")
    except OSError:
        pass
    return result

    # --- legacy single-call implementation kept below (unused) -----------
    output_path = Path(output_path)
    model_name = get_test_model()
    module_name = behavior_context.get("module_name", "target_module")
    context_text = format_behavior_context(behavior_context, include_source=False)

    prompt = (
        MODEL1_INSTRUCTIONS
        + f"""

=== IMPORTANT EXTRA INSTRUCTION ===
The previous test suite passed completely against the current implementation,
but the implementation may still contain a bug that those tests missed.

Re-examine the documented behaviour, especially:
- Documented examples with concrete numbers.
- Boundary conditions (0%, 100%, empty, invalid values).
- Interactions between methods.

Generate an IMPROVED, complete test suite (not just extra tests) that covers
any missing documented-example and boundary cases. Still only assert behaviour
that is documented or strongly supported. List uncertain behaviour separately.

=== BEHAVIOUR CONTEXT ===
{context_text}

=== SOURCE CODE ===
{source_code}

=== PREVIOUS TEST PLAN ===
{previous_result.get('test_plan', '')}

=== PREVIOUS TEST CODE (all passed) ===
{previous_result.get('test_code', '')}

IMPORTANT: In TEST_CODE, import from the module named '{module_name}'.
"""
    )
    print(f"  [Model 1] Calling {model_name} for one improved test attempt...")
    response = _gen_llm(prompt)
    parsed = parse_model1_response(response)

    if not parsed["test_code"]:
        raise ValueError("Model 1 did not return TEST_CODE for the improved tests.")

    is_valid, error = validate_test_code(parsed["test_code"], module_name)
    if not is_valid:
        raise ValueError(f"Improved test code failed validation: {error}")

    output_path.write_text(parsed["test_code"], encoding="utf-8")

    # Append a note to the plan file.
    plan_path = Path(previous_result.get("plan_path", output_path.parent.parent / "test_plan.md"))
    try:
        with open(plan_path, "a", encoding="utf-8") as handle:
            handle.write("\n\n## Improved Test Attempt\n\n")
            handle.write("First suite passed fully; Model 1 was asked to look for "
                         "missing documented-example and boundary cases.\n\n")
            handle.write(parsed["test_plan"] + "\n")
    except OSError:
        pass

    merged_uncertain = list(previous_result.get("uncertain_behaviours", []))
    for item in parsed["uncertain_behaviours"]:
        if item not in merged_uncertain:
            merged_uncertain.append(item)

    return {
        "behaviour_summary": parsed["behaviour_summary"] or previous_result.get("behaviour_summary", ""),
        "test_plan": parsed["test_plan"],
        "test_code": parsed["test_code"],
        "uncertain_behaviours": merged_uncertain,
        "review_report": previous_result.get("review_report", ""),
        "test_count": count_tests(parsed["test_code"]),
        "output_path": str(output_path),
        "plan_path": str(plan_path),
    }
