"""
repair_agent.py
---------------
Module 4: AI Bug Detection and Repair (Model 2).

Receives the original source, behaviour context, generated tests and the
real Pytest failure output. Asks Model 2 for ROOT_CAUSE / REPAIR_EXPLANATION /
FIXED_CODE, validates the fixed code with AST, and returns it.

This module never writes the fix to disk. main.py first validates the
candidate in a temporary environment and writes it into the original
target file only if every generated test passes there.
"""

import ast
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def _max_parallel_workers() -> int:
    """Parallel repair workers (env MAX_PARALLEL_CHUNKS, default 6)."""
    try:
        return max(1, min(12, int(os.getenv("MAX_PARALLEL_CHUNKS", "6"))))
    except ValueError:
        return 6

from behavior_reader import (
    format_behavior_context,
    format_compact_index,
    get_code_chunk,
)
from llm_client import call_llm, get_repair_model

MODEL2_INSTRUCTIONS = """You are an experienced Python debugging and automated program repair engineer.

Your job is to identify and correct the actual programming bug.

You are given:

1. Original Python source code.
2. Intended behaviour and requirements.
3. Generated test cases.
4. The reasoning behind each test.
5. Actual test execution results.

Perform these steps:

STEP 1: Understand the original class and its methods.

STEP 2: Understand the intended behaviour from the documentation and specification.

STEP 3: Analyse the failed tests.

STEP 4: Identify the root cause of each relevant failure.

STEP 5: Explain why the current implementation produces incorrect results.

STEP 6: Generate the smallest reasonable code correction.

STEP 7: Preserve the original class name, method names, parameters and expected functionality.

STEP 8: Do not modify the test cases.

STEP 9: Do not remove validation rules just to make tests pass.

STEP 10: Do not introduce unrelated changes.

IMPORTANT:

Do not blindly trust every generated test if its expected behaviour is unsupported or marked uncertain.

Prioritise explicit user specifications and documented requirements.

If the tests contradict the documented behaviour, explain the conflict rather than changing correct code to satisfy an incorrect test.

Return:

ROOT_CAUSE:
Explain the bug in simple language.

REPAIR_EXPLANATION:
Explain what needs to change.

FIXED_CODE:
Return the complete corrected Python source file.

Do not return Markdown code fences around FIXED_CODE.
"""


def _extract_section(text: str, start_marker: str, end_marker: str = None) -> str:
    """Extract text between two markers."""
    start = text.upper().find(start_marker.upper())
    if start == -1:
        return ""
    start = start + len(start_marker)
    # Skip the ":" that usually follows a marker, e.g. "FIXED_CODE:".
    if start < len(text) and text[start] == ":":
        start += 1
    if end_marker:
        end = text.upper().find(end_marker.upper(), start)
        if end == -1:
            return text[start:].strip()
        return text[start:end].strip()
    return text[start:].strip()


def _clean_fixed_code(code: str) -> str:
    """Remove markdown fences from FIXED_CODE if the model added them anyway."""
    cleaned = code.strip()
    # Remove a leading ```python / ``` fence and trailing fence.
    cleaned = re.sub(r"^```(?:python)?\s*\n", "", cleaned)
    cleaned = re.sub(r"\n```\s*$", "", cleaned)
    return cleaned.strip() + "\n"


def parse_repair_response(response: str) -> dict:
    """Split Model 2's response into root cause / explanation / fixed code."""
    root_cause = _extract_section(response, "ROOT_CAUSE", "REPAIR_EXPLANATION")
    explanation = _extract_section(response, "REPAIR_EXPLANATION", "FIXED_CODE")
    fixed_raw = _extract_section(response, "FIXED_CODE")
    fixed_code = _clean_fixed_code(fixed_raw) if fixed_raw else ""
    return {
        "root_cause": root_cause,
        "repair_explanation": explanation,
        "fixed_code": fixed_code,
        "raw_response": response,
    }


def validate_fixed_code(fixed_code: str, behavior_context: dict) -> tuple:
    """
    Basic checks on the proposed fix:
        - Not empty.
        - Syntax is valid.
        - Original class names are still present.

    Returns (is_valid, error_message).
    """
    if not fixed_code or not fixed_code.strip():
        return False, "Model 2 returned empty FIXED_CODE."

    if behavior_context.get("language") == "javascript":
        # JavaScript: original class names must still be present, and
        # the syntax must pass `node --check` when Node is available.
        for cls in behavior_context.get("classes", []):
            if f"class {cls['name']}" not in fixed_code:
                return False, f"Fixed code is missing the original class: {cls['name']}"
        node = shutil.which("node")
        if node:
            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                        "w", suffix=".js", delete=False, encoding="utf-8") as handle:
                    handle.write(fixed_code)
                    tmp_path = handle.name
                completed = subprocess.run(
                    [node, "--check", tmp_path],
                    capture_output=True, text=True, timeout=30, shell=False)
                if completed.returncode != 0:
                    detail = (completed.stderr or completed.stdout or "").strip()
                    return False, f"Fixed JS code has a syntax error: {detail[:300]}"
            except (OSError, subprocess.TimeoutExpired) as error:
                return False, f"Could not syntax-check fixed JS code: {error}"
            finally:
                if tmp_path:
                    Path(tmp_path).unlink(missing_ok=True)
        return True, ""

    try:
        tree = ast.parse(fixed_code)
    except SyntaxError as error:
        return False, f"Fixed code has a syntax error: {error}"

    # The fix must keep the original class names.
    found_classes = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
    }
    for cls in behavior_context.get("classes", []):
        if cls["name"] not in found_classes:
            return False, f"Fixed code is missing the original class: {cls['name']}"

    return True, ""


def _failed_test_names(output: str):
    """Ordered unique failing test names from Pytest output."""
    names = []
    for name in re.findall(r"FAILED\s+\S+::(test_\w+)", output or ""):
        if name not in names:
            names.append(name)
    for name in re.findall(r"^_{3,}\s+(test_\w+)\s+_{3,}", output or "", re.M):
        if name not in names:
            names.append(name)
    return names


def _passed_test_names(output: str):
    """Ordered unique passing test names (names only, for the prompt)."""
    names = []
    for name in re.findall(r"(test_\w+)\s+PASSED", output or ""):
        if name not in names:
            names.append(name)
    return names


def _extract_test_code(generated_tests: str, wanted_names) -> str:
    """
    Extract imports, helper functions and ONLY the wanted test
    functions from the generated suite (AST source segments).
    Falls back to the full suite if parsing/extraction fails.
    """
    if not wanted_names:
        return generated_tests
    try:
        tree = ast.parse(generated_tests)
    except SyntaxError:
        return generated_tests
    wanted = set(wanted_names)
    parts = []
    for node in tree.body:
        segment = ast.get_source_segment(generated_tests, node) or ""
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            parts.append(segment)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("test_") or node.name in wanted:
                parts.append(segment)
        else:
            parts.append(segment)
    extracted = "\n\n".join(part for part in parts if part.strip())
    return extracted or generated_tests


def _filter_failure_output(output: str, max_chars: int = 7000) -> str:
    """Keep only the FAILURES section + summary; drop passed-test noise."""
    text = output or ""
    start = text.find("=== FAILURES ===")
    if start == -1:
        start = text.find("FAILURES ===")
    filtered = text[start:] if start != -1 else text
    if len(filtered) > max_chars:
        filtered = filtered[:max_chars] + "\n... (failure output truncated)"
    return filtered


def _mentioned_classes(behavior_context: dict, *texts) -> list:
    """Class names from the context that appear in any of the texts."""
    joined = "\n".join(texts)
    return [chunk["name"] for chunk in behavior_context.get("code_chunks", [])
            if chunk.get("kind") == "class" and chunk["name"] in joined]


def _splice_class_chunks(original_code: str, chunk_code: str) -> str:
    """
    Replace class definitions in the original file with corrected
    class code returned by the model (large-file repair mode).
    Returns the spliced complete file, or "" if no class matched.
    """
    try:
        original_tree = ast.parse(original_code)
        chunk_tree = ast.parse(chunk_code)
    except SyntaxError:
        return ""

    original_classes = {
        node.name: node for node in original_tree.body
        if isinstance(node, ast.ClassDef)
    }
    replacements = []
    for node in chunk_tree.body:
        if isinstance(node, ast.ClassDef) and node.name in original_classes:
            segment = ast.get_source_segment(chunk_code, node) or ""
            replacements.append((original_classes[node.name], segment))
    if not replacements:
        return ""

    lines = original_code.splitlines()
    # Replace from the bottom up so earlier line numbers stay valid.
    for original_node, segment in sorted(
            replacements, key=lambda item: item[0].lineno, reverse=True):
        lines[original_node.lineno - 1:original_node.end_lineno] = \
            segment.splitlines()
    return "\n".join(lines) + "\n"


def _class_segment(code: str, class_name: str) -> str:
    """Return the current source segment of one class ('' if absent)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return ast.get_source_segment(code, node) or ""
    return ""


def _filter_failed_code_for_class(generated_tests: str, failed_names,
                                  class_name: str, behavior_context: dict) -> str:
    """Failed test code relevant to one class (all of it if unsure)."""
    all_failed = _extract_test_code(generated_tests, failed_names)
    method_names = []
    for cls in behavior_context.get("classes", []):
        if cls["name"] == class_name:
            method_names = [m["name"] for m in cls.get("methods", [])]
    try:
        tree = ast.parse(all_failed)
    except SyntaxError:
        return all_failed
    parts = []
    for node in tree.body:
        segment = ast.get_source_segment(all_failed, node) or ""
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            parts.append(segment)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (not node.name.startswith("test_")
                    or class_name in segment
                    or any(name in segment for name in method_names)):
                parts.append(segment)
        else:
            parts.append(segment)
    filtered = "\n\n".join(part for part in parts if part.strip())
    return filtered or all_failed


def _diagnose_classes(behavior_context, failed_code, filtered_output,
                      progress_callback=None):
    """
    One small call: which classes' OWN code causes the failures?
    Returns class names in context order (may be empty). Correct
    classes used merely as test fixtures must not be listed.
    """
    index_text = format_compact_index(behavior_context)
    prompt = f"""Identify the root-cause classes from these test failures.

Return EXACTLY one line:
CLASSES: Name1, Name2

List ONLY classes whose own implementation contradicts their
docstrings and causes failures. Do NOT list correct classes that
tests merely use to build objects (fixtures). No code, no explanation.

=== MODULE INDEX ===
{index_text}

=== FAILED TESTS ===
{failed_code}

=== FAILURE OUTPUT ===
{filtered_output}
"""
    if progress_callback:
        progress_callback("Model 2 is identifying the buggy class(es)…")
    try:
        response = call_llm(prompt, get_repair_model())
    except (RuntimeError, ValueError):
        return []
    known = [chunk["name"] for chunk in behavior_context.get("code_chunks", [])
             if chunk.get("kind") == "class"]
    found = []
    for line in response.splitlines():
        if "CLASSES:" in line.upper():
            tail = line.split(":", 1)[1] if ":" in line else ""
            for name in known:
                if name in tail and name not in found:
                    found.append(name)
    # Preserve context order for deterministic repairs.
    return [name for name in known if name in found]


def _repair_large_file(source_code, behavior_context, generated_tests,
                       test_results, test_plan, failed_names, passed_names,
                       failed_code, filtered_output, mentioned,
                       progress_callback=None) -> dict:
    """
    Repair a large file one class at a time. Each Model 2 call returns
    ONLY one corrected class; the class is spliced back into the full
    file locally. Independent class repairs run in parallel
    (MAX_PARALLEL_CHUNKS workers, default 6). One class failing does
    not discard the other classes' repairs; unrepaired classes are
    reported and validation will judge the combined result.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    index_text = format_compact_index(behavior_context)
    header = behavior_context.get("header_code", "")

    def repair_one(class_name):
        segment = _class_segment(source_code, class_name)
        if not segment:
            segment = get_code_chunk(behavior_context, class_name)
        class_failed_code = _filter_failed_code_for_class(
            generated_tests, failed_names, class_name, behavior_context)
        prompt = (
            MODEL2_INSTRUCTIONS
            + "\n\n=== MODULE INDEX (specification + signatures) ===\n"
            + index_text
            + "\n\n=== MODULE HEADER ===\n" + header
            + f"\n\n=== CLASS TO FIX: {class_name} ===\n" + segment
            + "\n\n=== MODEL 1 TEST PLAN (compact) ===\n"
            + (test_plan or "(not provided)")[:4000]
            + "\n\n=== FAILED TESTS RELEVANT TO THIS CLASS ===\n"
            + class_failed_code
            + "\n\n=== PASSING TESTS (names only) ===\n"
            + (", ".join(passed_names) if passed_names else "(none)")
            + "\n\n=== ACTUAL PYTEST FAILURE OUTPUT (filtered) ===\n"
            + filtered_output
            + "\n\nOUTPUT OVERRIDE: In FIXED_CODE return ONLY the complete "
              f"corrected class definition of {class_name}, nothing else. "
              "It will be spliced into the original file locally."
        )
        print(f"  [Model 2] Repairing class {class_name} "
              f"({len(mentioned)} class(es) in this repair)...")
        if progress_callback:
            progress_callback(f"Model 2 is repairing {class_name}…")
        response = call_llm(prompt, get_repair_model())
        return class_name, parse_repair_response(response)

    results = []
    repair_failures = []
    with ThreadPoolExecutor(max_workers=_max_parallel_workers()) as executor:
        futures = {executor.submit(repair_one, name): name
                   for name in mentioned}
        for future in as_completed(futures):
            class_name = futures[future]
            try:
                results.append(future.result())
            except Exception as error:  # keep other classes' repairs
                repair_failures.append(class_name)
                print(f"  [Model 2] [Warning] Repair of class {class_name} "
                      f"failed and will remain unrepaired: {error}")
    if repair_failures and not results:
        raise ValueError(
            f"All class repairs failed. First failure: {repair_failures[0]}")
    # Deterministic order (context order) for splicing.
    order = {name: index for index, name in enumerate(mentioned)}
    results.sort(key=lambda item: order.get(item[0], 0))

    current_code = source_code
    causes = []
    explanations = []
    for failed_name in repair_failures:
        causes.append(f"{failed_name}: repair call failed (left unrepaired)")
    for class_name, parsed in results:
        causes.append(f"{class_name}: {parsed['root_cause']}")
        explanations.append(f"{class_name}: {parsed['repair_explanation']}")
        ok_direct, _ = validate_fixed_code(parsed["fixed_code"],
                                           behavior_context)
        if ok_direct:
            current_code = parsed["fixed_code"]
            continue
        spliced = _splice_class_chunks(current_code, parsed["fixed_code"])
        if not spliced:
            raise ValueError(
                f"Model 2 returned no usable code for class {class_name}.")
        current_code = spliced

    is_valid, error = validate_fixed_code(current_code, behavior_context)
    if not is_valid:
        raise ValueError(f"Model 2 returned invalid fixed code: {error}")

    return {
        "root_cause": "\n\n".join(causes),
        "repair_explanation": "\n\n".join(explanations),
        "fixed_code": current_code,
        "raw_response": "(large-file repair: one call per class)",
    }


def repair_code(source_code: str, behavior_context: dict,
                generated_tests: str, test_results: dict,
                test_plan: str = "", progress_callback=None) -> dict:
    """
    Ask Model 2 to repair the code.
        source_code: current (buggy) source code text.
        behavior_context: dict from behavior_reader.
        generated_tests: generated test code text.
        test_results: result dict from test_runner.run_tests().
        test_plan: Model 1's test plan / reasoning text.

    Returns:
        dict with root_cause, repair_explanation, fixed_code.
    """
    model_name = get_repair_model()

    failure_output = (
        (test_results.get("output") or "")
        + "\n"
        + (test_results.get("error") or "")
    ).strip()

    # --- Token-efficient prompt assembly (Phase 1) -------------------------
    # Send: compact index (spec + signatures), FAILED tests only, the
    # filtered failure section, and passing test NAMES (they must keep
    # passing, but their code does not help the diagnosis).
    failed_names = _failed_test_names(failure_output)
    passed_names = _passed_test_names(failure_output)
    failed_code = _extract_test_code(generated_tests, failed_names)
    filtered_output = _filter_failure_output(failure_output)
    index_text = format_compact_index(behavior_context)
    mentioned = _mentioned_classes(
        behavior_context, failure_output, failed_code)

    # Large files: diagnose first, then repair one buggy class at a time.
    # (Python-only path; JavaScript always uses the single-call repair.)
    if (behavior_context.get("language") != "javascript"
            and len(source_code) > 24000 and mentioned):
        diagnosed = _diagnose_classes(
            behavior_context, failed_code, filtered_output,
            progress_callback=progress_callback)
        effective = diagnosed or mentioned
        print(f"  [Model 2] Classes to repair: {', '.join(effective)}")
        return _repair_large_file(
            source_code, behavior_context, generated_tests, test_results,
            test_plan, failed_names, passed_names, failed_code,
            filtered_output, effective,
            progress_callback=progress_callback)

    chunk_mode = False

    if chunk_mode:
        relevant_parts = []
        header = behavior_context.get("header_code", "")
        if header.strip():
            relevant_parts.append("--- MODULE HEADER ---\n" + header)
        for name in mentioned:
            relevant_parts.append(
                f"--- CLASS {name} (fix this) ---\n"
                + get_code_chunk(behavior_context, name))
        source_section = (
            "=== RELEVANT SOURCE (large file: return ONLY the complete "
            "corrected code for the class(es) shown, nothing else) ===\n"
            + "\n\n".join(relevant_parts))
        output_note = (
            "\n\nOUTPUT OVERRIDE FOR LARGE FILES: In FIXED_CODE return "
            "ONLY the complete corrected class definition(s) for: "
            + ", ".join(mentioned)
            + ". Do not return other classes or imports; they will be "
              "spliced back into the original file locally.")
    else:
        source_section = "=== ORIGINAL SOURCE CODE ===\n" + source_code
        output_note = ""

    prompt = (
        MODEL2_INSTRUCTIONS
        + "\n\n=== MODULE INDEX (specification + signatures) ===\n"
        + index_text
        + "\n\n" + source_section
        + "\n\n=== MODEL 1 TEST PLAN (compact) ===\n"
        + (test_plan or "(not provided)")[:5000]
        + f"\n\n=== FAILED TESTS ONLY ({len(failed_names)}) ===\n"
        + failed_code
        + "\n\n=== PASSING TESTS (names only - must keep passing) ===\n"
        + (", ".join(passed_names) if passed_names else "(none recorded)")
        + "\n\n=== ACTUAL PYTEST FAILURE OUTPUT (filtered) ===\n"
        + filtered_output
        + output_note
    )

    if behavior_context.get("language") == "javascript":
        prompt += (
            "\n\nLANGUAGE OVERRIDE: The code and tests are JavaScript, "
            "not Python. Tests use Node's built-in test runner "
            "(node:test) and the failure output is Node TAP output. "
            "In FIXED_CODE return the COMPLETE corrected JavaScript "
            "file, preserving all class names, method names and the "
            "module.exports statement. Do not return Python code."
        )

    print(f"  [Model 2] Calling {model_name} to diagnose and repair...")
    if progress_callback:
        progress_callback("Model 2 is diagnosing the failures and writing a fix…")
    response = call_llm(prompt, model_name)
    parsed = parse_repair_response(response)

    is_valid, error = validate_fixed_code(parsed["fixed_code"], behavior_context)
    if not is_valid and "missing the original class" in error:
        # Large-file mode: the model returned only the fixed class(es).
        # Splice them back into the complete original file locally.
        spliced = _splice_class_chunks(source_code, parsed["fixed_code"])
        if spliced:
            ok_spliced, _ = validate_fixed_code(spliced, behavior_context)
            if ok_spliced:
                parsed["fixed_code"] = spliced
                is_valid = True
    if not is_valid:
        raise ValueError(f"Model 2 returned invalid fixed code: {error}")

    return parsed
