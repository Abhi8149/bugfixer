"""
test_runner.py
--------------
Module 3: Test Execution Engine.

Executes generated tests with Pytest in a subprocess and reports counts.
Also provides the SHA-256 hash helpers used to prove the test file did
not change between the "before repair" and "after repair" runs.

Safety notes:
    - shell=True is never used.
    - A timeout is enforced.
    - This is a basic safeguard, not a full security sandbox.
"""

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TIMEOUT_SECONDS = 120


def compute_file_hash(file_path) -> str:
    """Return the SHA-256 hex digest of a file."""
    path = Path(file_path)
    hasher = hashlib.sha256()
    hasher.update(path.read_bytes())
    return hasher.hexdigest()


def _parse_counts(output: str) -> tuple:
    """
    Extract (passed, failed) counts from pytest output.

    Pytest summary looks like: "3 failed, 7 passed in 0.42s"
    We parse those numbers; missing values default to 0.
    Also counts lines starting with FAILED for a fallback failed count.
    """
    passed = 0
    failed = 0

    passed_match = re.search(r"(\d+)\s+passed", output)
    if passed_match:
        passed = int(passed_match.group(1))

    failed_match = re.search(r"(\d+)\s+failed", output)
    if failed_match:
        failed = int(failed_match.group(1))

    error_match = re.search(r"(\d+)\s+error", output)
    if error_match and failed == 0:
        # Collection errors etc. Count them as failures for reporting.
        failed = int(error_match.group(1))

    return passed, failed


def _parse_node_counts(output: str) -> tuple:
    """
    Extract (passed, failed) from Node's built-in test runner output.
    Depending on Node version/terminal, the summary looks like
    '# pass 5' / '# fail 2' (TAP) or 'pass 5' / 'fail 2' lines
    prefixed with an info symbol in the spec reporter.
    """
    passed_match = re.search(r"(?:#|ℹ)?\s*pass\s+(\d+)", output)
    failed_match = re.search(r"(?:#|ℹ)?\s*fail\s+(\d+)", output)
    passed = int(passed_match.group(1)) if passed_match else 0
    failed = int(failed_match.group(1)) if failed_match else 0
    return passed, failed


def _parse_junit_counts(junit_path: Path):
    """(passed, failed) from a JUnit XML report, or None if unreadable."""
    try:
        root = ET.parse(junit_path).getroot()
    except (OSError, ET.ParseError):
        return None
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = failures = errors = skipped = 0
    for suite in suites:
        total += int(suite.get("tests", 0))
        failures += int(suite.get("failures", 0))
        errors += int(suite.get("errors", 0))
        skipped += int(suite.get("skipped", 0))
    failed = failures + errors
    passed = max(0, total - failed - skipped)
    return passed, failed


def _read_coverage(execution_root: Path, coverage_target: str):
    """
    Run `coverage json` after a coverage run and return coverage data
    for the target module file:
    {"percent": float, "missing_lines": [int], "target": name} or None.
    """
    json_path = execution_root / ".bugfixer_coverage.json"
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "coverage", "json", "-o", str(json_path)],
            cwd=str(execution_root), capture_output=True, text=True,
            timeout=60, shell=False)
        if completed.returncode != 0 or not json_path.exists():
            return None
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None

    for file_name, file_data in (data.get("files") or {}).items():
        if Path(file_name).name != coverage_target:
            continue
        summary = file_data.get("summary") or {}
        return {
            "percent": round(float(summary.get("percent_covered", 0.0)), 2),
            "missing_lines": file_data.get("missing_lines") or [],
            "target": coverage_target,
        }
    return None


def get_uncovered_methods(behavior_context: dict, coverage_data,
                          existing_test_code: str = "") -> list:
    """
    Names ('Class.method') that still need tests:
    - With coverage data: methods whose line range contains missed lines.
    - Without coverage data: public methods never mentioned in tests.
    """
    uncovered = []

    def add(name):
        if name not in uncovered:
            uncovered.append(name)

    missing = set((coverage_data or {}).get("missing_lines") or [])
    for cls in behavior_context.get("classes", []):
        for method in cls.get("methods", []):
            if method["name"].startswith("_"):
                continue
            full_name = f"{cls['name']}.{method['name']}"
            if coverage_data:
                start = method.get("start_line") or 0
                end = method.get("end_line") or start
                if any(start <= line <= end for line in missing):
                    add(full_name)
            elif method["name"] not in existing_test_code:
                add(full_name)
    for func in behavior_context.get("functions", []):
        if coverage_data:
            start = func.get("start_line") or 0
            end = func.get("end_line") or start
            if any(start <= line <= end for line in missing):
                add(func["name"])
        elif func["name"] not in existing_test_code:
            add(func["name"])
    return uncovered


def run_tests(execution_dir, test_file, coverage_target=None) -> dict:
    """
    Run a pytest test file and return a simple result dictionary.

    Args:
        execution_dir: working directory for the subprocess
                       (a temporary environment folder created by main.py
                       containing a module copy and the generated tests).
        test_file: path to the test file to execute.

    Returns:
        {
            "passed": bool (True only if return_code == 0),
            "output": combined stdout text,
            "error": stderr text,
            "return_code": int,
            "passed_count": int,
            "failed_count": int,
        }
    """
    execution_root = Path(execution_dir)
    test_path = Path(test_file)

    if not test_path.exists():
        return {
            "passed": False,
            "output": "",
            "error": f"Test file not found: {test_path}",
            "return_code": -1,
            "passed_count": 0,
            "failed_count": 0,
        }

    is_javascript = test_path.suffix.lower() in (".js", ".mjs", ".cjs")
    junit_path = execution_root / ".bugfixer_junit.xml"
    use_coverage = bool(
        coverage_target and not is_javascript
        and importlib.util.find_spec("coverage") is not None)

    if is_javascript:
        # JavaScript: Node's built-in test runner (no npm packages needed).
        node = shutil.which("node")
        if not node:
            return {
                "passed": False,
                "output": "",
                "error": "Node.js was not found on PATH. Install Node.js "
                         "to test JavaScript code.",
                "return_code": -1,
                "passed_count": 0,
                "failed_count": 0,
            }
        command = [node, "--test", str(test_path)]
    else:
        # Quiet mode (-q) for speed; per-test results come from the
        # JUnit XML report instead of scraping verbose text. Coverage,
        # when requested, is collected in this same run.
        pytest_args = [
            "-m", "pytest",
            str(test_path),
            "-q",
            "--tb=short",
            "-p", "no:cacheprovider",
            f"--junitxml={junit_path}",
        ]
        if use_coverage:
            command = ([sys.executable, "-m", "coverage", "run",
                        f"--source={execution_root}"]
                       + pytest_args)
        else:
            command = [sys.executable] + pytest_args

    try:
        completed = subprocess.run(
            command,
            cwd=str(execution_root),
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "passed": False,
            "output": "",
            "error": f"Test execution timed out after {TIMEOUT_SECONDS} seconds.",
            "return_code": -1,
            "passed_count": 0,
            "failed_count": 0,
        }
    except OSError as error:
        return {
            "passed": False,
            "output": "",
            "error": f"Could not start pytest: {error}",
            "return_code": -1,
            "passed_count": 0,
            "failed_count": 0,
        }

    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    coverage_data = None
    if is_javascript:
        passed_count, failed_count = _parse_node_counts(output)
    else:
        junit_counts = _parse_junit_counts(junit_path)
        if junit_counts is not None:
            passed_count, failed_count = junit_counts
        else:
            passed_count, failed_count = _parse_counts(output)
        if use_coverage:
            coverage_data = _read_coverage(execution_root, coverage_target)

    return {
        "passed": completed.returncode == 0,
        "output": completed.stdout or "",
        "error": completed.stderr or "",
        "return_code": completed.returncode,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "coverage": coverage_data,
    }


def get_failed_test_names(result: dict, language: str = "python"):
    """Ordered unique names/titles of failing tests from a run result."""
    output = combined_output(result)
    names = []

    def add(name):
        cleaned = name.strip()
        if cleaned and cleaned not in names:
            names.append(cleaned)

    if language == "javascript":
        # Node spec reporter: 'x <title> (1.23ms)'; TAP: 'not ok 1 - <title>'
        for name in re.findall(r"(?m)^✖\s+(.+?)\s*\([\d.]+m?s\)\s*$", output):
            add(name)
        for name in re.findall(r"(?m)^not ok\s+\d+\s+-\s+(.+)$", output):
            add(name)
        if not names:
            for name in re.findall(r"(?m)^✖\s+(.+)$", output):
                add(name)
    else:
        for name in re.findall(r"FAILED\s+\S+::(test_\w+)", output):
            add(name)
        for name in re.findall(r"^_{3,}\s+(test_\w+)\s+_{3,}", output, re.M):
            add(name)
    return names


def combined_output(result: dict) -> str:
    """Return stdout + stderr as one string (handy for sending to Model 2)."""
    return ((result.get("output") or "") + "\n" + (result.get("error") or "")).strip()
