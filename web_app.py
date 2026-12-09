"""
web_app.py
----------
Simple web interface for BugFixer Lite (Flask).

Flow:
    - User pastes buggy Python code; behaviour text is OPTIONAL.
    - Processing runs in a BACKGROUND thread (Model 1 -> Pytest ->
      Model 2 -> Pytest). The browser polls for progress, so the page
      never freezes while the AI is working.
    - Result page shows original (left, buggy lines RED) vs fixed
      (right, changed lines GREEN), aligned with difflib.

Run:
    python web_app.py   ->  http://127.0.0.1:5000

Safety: pasted code executes only inside an auto-deleted temporary
folder with the usual import checks. Basic safeguard, not a sandbox:
only paste code you trust.
"""

import difflib
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

from flask import Flask, jsonify, render_template, request

import behavior_reader
import main as pipeline  # reuse _prepare_temp_environment()
import repair_agent
import test_generator
import test_runner

app = Flask(__name__)

MAX_CODE_CHARS = 300_000
MODULE_NAME = "pasted_code"

DEMO_CODE = '''class DiscountCalculator:
    """Calculate prices after a percentage discount."""

    def final_price(self, price, discount_percent):
        """
        Rules:
        - Price cannot be negative.
        - Discount must be between 0 and 100.
        - A 10 percent discount on 100 gives 90.
        - A 100 percent discount gives 0.
        - Result is rounded to two decimal places.
        """
        if price < 0:
            raise ValueError("Price cannot be negative")
        if discount_percent < 0 or discount_percent > 100:
            raise ValueError("Invalid discount percentage")
        total = price * (1 - discount_percent)
        return round(total, 2)
'''


def _progress(callback, message):
    if callback:
        try:
            callback(message)
        except Exception:
            pass


def build_diff_rows(original_code: str, fixed_code: str):
    """
    Align original/fixed lines for the side-by-side view.
    CSS classes: "" unchanged, "line-bad" original changed/removed (red),
    "line-good" fixed changed/added (green).
    """
    original_lines = original_code.splitlines()
    fixed_lines = fixed_code.splitlines()
    matcher = difflib.SequenceMatcher(None, original_lines, fixed_lines,
                                      autojunk=False)
    rows = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                rows.append({
                    "left_no": i1 + offset + 1,
                    "left_text": original_lines[i1 + offset],
                    "left_class": "",
                    "right_no": j1 + offset + 1,
                    "right_text": fixed_lines[j1 + offset],
                    "right_class": "",
                })
        elif tag == "replace":
            span = max(i2 - i1, j2 - j1)
            for offset in range(span):
                left_exists = i1 + offset < i2
                right_exists = j1 + offset < j2
                rows.append({
                    "left_no": i1 + offset + 1 if left_exists else "",
                    "left_text": original_lines[i1 + offset] if left_exists else "",
                    "left_class": "line-bad" if left_exists else "",
                    "right_no": j1 + offset + 1 if right_exists else "",
                    "right_text": fixed_lines[j1 + offset] if right_exists else "",
                    "right_class": "line-good" if right_exists else "",
                })
        elif tag == "delete":
            for offset in range(i2 - i1):
                rows.append({
                    "left_no": i1 + offset + 1,
                    "left_text": original_lines[i1 + offset],
                    "left_class": "line-bad",
                    "right_no": "", "right_text": "", "right_class": "",
                })
        elif tag == "insert":
            for offset in range(j2 - j1):
                rows.append({
                    "left_no": "", "left_text": "", "left_class": "",
                    "right_no": j1 + offset + 1,
                    "right_text": fixed_lines[j1 + offset],
                    "right_class": "line-good",
                })
    return rows


DEMO_CODE_JS = '''class DiscountCalculator {
  /**
   * Rules:
   * - Price cannot be negative.
   * - Discount must be between 0 and 100.
   * - A 10 percent discount on 100 gives 90.
   * - A 100 percent discount gives 0.
   * - Result is rounded to two decimal places.
   */
  finalPrice(price, discountPercent) {
    if (price < 0) {
      throw new Error("Price cannot be negative");
    }
    if (discountPercent < 0 || discountPercent > 100) {
      throw new Error("Invalid discount percentage");
    }
    const total = price * (1 - discountPercent);
    return Math.round(total * 100) / 100;
  }
}

module.exports = { DiscountCalculator };
'''


def process_code(source_code: str, behaviour_text: str,
                 progress_callback=None, language: str = "python",
                 clarification_callback=None) -> dict:
    """Run the full BugFixer pipeline on pasted code. Returns a result dict."""
    if language not in ("python", "javascript"):
        raise ValueError("Language must be 'python' or 'javascript'.")
    if not source_code or not source_code.strip():
        raise ValueError("Please paste some code first.")
    if len(source_code) > MAX_CODE_CHARS:
        raise ValueError(f"Code is too large (max {MAX_CODE_CHARS} characters).")

    result = {
        "original_code": source_code,
        "fixed_code": source_code,
        "rows": build_diff_rows(source_code, source_code),
        "status": "not_run",
        "status_text": "",
        "root_cause": "",
        "repair_explanation": "",
        "test_cases_generated": 0,
        "tests_before": {"passed": 0, "failed": 0},
        "tests_after": {"passed": 0, "failed": 0},
        "repair_attempts": 0,
        "uncertain_behaviours": [],
        "generated_tests": "",
        "test_plan": "",
        "error": "",
        "manual_tests_available": False,
        "manual_test_cases": 0,
        "ai_extra_test_cases": 0,
        "ai_extra_tests_before": {"passed": 0, "failed": 0},
        "oracle_conflicts": [],
        "line_coverage_percent": None,
        "coverage_rounds": 0,
        "uncovered_methods": [],
        "clarified_blocks": [],
    }

    extension = ".js" if language == "javascript" else ".py"

    with tempfile.TemporaryDirectory(prefix="bugfixer_web_") as temp_name:
        temp_root = Path(temp_name)
        target_file = temp_root / f"{MODULE_NAME}{extension}"
        target_file.write_text(source_code, encoding="utf-8")

        spec_file = None
        if behaviour_text and behaviour_text.strip():
            spec_file = temp_root / "behavior_spec.md"
            spec_file.write_text(behaviour_text, encoding="utf-8")

        _progress(progress_callback, "Understanding your code…")
        context = behavior_reader.understand_behavior(target_file, spec_file)

        # Manual tests pasted in the behaviour text are the primary
        # must-pass suite (used verbatim); AI tests become extras.
        manual_mode = bool(context.get("manual_tests_available"))
        if manual_mode:
            manual_code, manual_count = \
                test_generator.get_validated_manual_tests(context)
            result["manual_tests_available"] = True
            result["manual_test_cases"] = manual_count
            test_file = (temp_root / "manual" / "tests"
                         / f"test_{MODULE_NAME}_manual{extension}")
            test_file.parent.mkdir(parents=True, exist_ok=True)
            test_file.write_text(manual_code, encoding="utf-8")
            gen_result = {
                "test_plan": "User-provided manual test cases "
                             "(must-pass primary suite).",
                "test_count": manual_count,
                "uncertain_behaviours": [],
                "plan_path": str(test_file),
            }
            _progress(progress_callback,
                      f"Found {manual_count} user manual test case(s)…")
        else:
            test_file = (temp_root / "generated" / "tests"
                         / f"test_{MODULE_NAME}_generated{extension}")
            gen_result = test_generator.generate_test_cases(
                context, source_code, test_file,
                progress_callback=progress_callback,
                clarification_callback=clarification_callback,
            )
        result["clarified_blocks"] = gen_result.get("clarified_blocks", [])
        generated_tests = test_file.read_text(encoding="utf-8")
        hash_before = test_runner.compute_file_hash(test_file)

        result["test_cases_generated"] = gen_result["test_count"]
        result["uncertain_behaviours"] = gen_result["uncertain_behaviours"]
        result["generated_tests"] = generated_tests
        result["test_plan"] = gen_result["test_plan"]

        _progress(progress_callback, "Running the generated tests on your code…")
        before_env = temp_root / "before_repair"
        before_test_file = pipeline._prepare_temp_environment(
            before_env, target_file.name, source_code,
            test_file.name, generated_tests)
        coverage_target = (target_file.name if language != "javascript" else None)
        result_before = test_runner.run_tests(
            before_env, before_test_file, coverage_target=coverage_target)

        if result_before["passed"] and not manual_mode:
            _progress(progress_callback,
                      "All tests passed — asking Model 1 for harder tests…")
            try:
                gen_result = test_generator.generate_improved_tests(
                    context, source_code, gen_result, test_file)
                generated_tests = test_file.read_text(encoding="utf-8")
                hash_before = test_runner.compute_file_hash(test_file)
                result["test_cases_generated"] = gen_result["test_count"]
                result["uncertain_behaviours"] = gen_result["uncertain_behaviours"]
                result["generated_tests"] = generated_tests
                before_env = temp_root / "before_repair_improved"
                before_test_file = pipeline._prepare_temp_environment(
                    before_env, target_file.name, source_code,
                    test_file.name, generated_tests)
                result_before = test_runner.run_tests(
                    before_env, before_test_file,
                    coverage_target=coverage_target)
            except (ValueError, RuntimeError):
                pass

        # CoverUp-style top-up (ONE round, AI mode only): keep top-up
        # tests only if line coverage actually rises; stop at 85%.
        if not manual_mode and language != "javascript":
            coverage0 = result_before.get("coverage")
            percent0 = coverage0["percent"] if coverage0 else None
            uncovered = test_runner.get_uncovered_methods(
                context, coverage0, generated_tests)
            result["uncovered_methods"] = uncovered
            result["line_coverage_percent"] = percent0
            if uncovered and (percent0 is None or percent0 < 85):
                _progress(progress_callback,
                          "Coverage top-up for uncovered methods…")
                try:
                    topup_code = test_generator.generate_topup_tests(
                        context, source_code, uncovered, generated_tests,
                        progress_callback=progress_callback)
                    if topup_code.strip():
                        previous = (generated_tests, hash_before, result_before)
                        combined = generated_tests.rstrip() + "\n\n" + topup_code
                        ok_combined, combine_error = \
                            test_generator._validate_generated(
                                combined, MODULE_NAME, language)
                        if not ok_combined:
                            raise ValueError(combine_error)
                        test_file.write_text(combined, encoding="utf-8")
                        generated_tests = combined
                        result["test_cases_generated"] = \
                            test_generator.count_tests(combined, language)
                        result["generated_tests"] = generated_tests
                        topup_env = temp_root / "before_repair_topup"
                        topup_file = pipeline._prepare_temp_environment(
                            topup_env, target_file.name, source_code,
                            test_file.name, generated_tests)
                        new_result = test_runner.run_tests(
                            topup_env, topup_file,
                            coverage_target=coverage_target)
                        coverage1 = new_result.get("coverage")
                        percent1 = coverage1["percent"] if coverage1 else None
                        if (percent1 is None or percent0 is None
                                or percent1 > percent0):
                            result_before = new_result
                            hash_before = test_runner.compute_file_hash(test_file)
                            result["coverage_rounds"] = 1
                            result["line_coverage_percent"] = percent1
                            result["uncovered_methods"] = \
                                test_runner.get_uncovered_methods(
                                    context, coverage1, generated_tests)
                        else:
                            generated_tests, hash_before, result_before = previous
                            test_file.write_text(generated_tests, encoding="utf-8")
                            result["generated_tests"] = generated_tests
                except (ValueError, RuntimeError):
                    pass

        result["tests_before"] = {
            "passed": result_before["passed_count"],
            "failed": result_before["failed_count"],
        }

        extra_failed = False
        if manual_mode:
            # AI extra tests: informational only, never a repair trigger.
            _progress(progress_callback,
                      "Generating AI extra tests (informational)…")
            try:
                extra_context = dict(context)
                extra_context["manual_test_code"] = ""
                extra_context["manual_tests_available"] = False
                extra_context["specification_text"] = re.sub(
                    r"```(?:python|javascript|js)?\s*\n.*?```",
                    "[manual tests omitted]",
                    extra_context.get("specification_text", ""),
                    flags=re.DOTALL | re.IGNORECASE)
                extra_test_file = (temp_root / "generated" / "tests"
                                   / f"test_{MODULE_NAME}_generated{extension}")
                extra_result = test_generator.generate_test_cases(
                    extra_context, source_code, extra_test_file,
                    progress_callback=progress_callback)
                extra_text = extra_test_file.read_text(encoding="utf-8")
                result["ai_extra_test_cases"] = extra_result["test_count"]
                # Show the manual suite as the primary generated_tests;
                # AI extras are summarized by counts only in this UI.
                extra_env = temp_root / "extra_before_repair"
                extra_env_file = pipeline._prepare_temp_environment(
                    extra_env, target_file.name, source_code,
                    extra_test_file.name, extra_text)
                extra_run = test_runner.run_tests(extra_env, extra_env_file)
                result["ai_extra_tests_before"] = {
                    "passed": extra_run["passed_count"],
                    "failed": extra_run["failed_count"],
                }
                extra_failed = extra_run["failed_count"] > 0
            except (ValueError, RuntimeError) as error:
                result["status_text"] = f"AI extra generation failed: {error}"

            # Conflict gate: a failing manual test that contradicts
            # explicit documented behaviour does NOT trigger repair.
            if not result_before["passed"]:
                failing_names = test_runner.get_failed_test_names(
                    result_before, context.get("language", "python"))
                review = test_generator.review_manual_tests(
                    context, generated_tests, failing_names)
                if review["conflicts"]:
                    result["oracle_conflicts"] = review["conflicts"]
                    result["status"] = "conflict"
                    result["status_text"] = (
                        "Conflict flagged: these failing manual tests "
                        "contradict documented behaviour, so no repair "
                        "was attempted: "
                        + ", ".join(review["conflicts"])
                        + ". Please decide whether the test or the "
                        "documentation is correct.")
                    return result

        if result_before["passed"]:
            if manual_mode and extra_failed:
                result["status"] = "manual_pass_extra_findings"
                result["status_text"] = (
                    "All USER manual tests passed, so no repair was "
                    "attempted. AI extra tests reported failures "
                    "(informational only - they cannot trigger repair).")
            elif manual_mode:
                result["status"] = "no_bug_found"
                result["status_text"] = (
                    "All USER manual tests passed (AI extra tests also "
                    "reported above). No fix was generated.")
            else:
                result["status"] = "no_bug_found"
                result["status_text"] = (
                    "All generated tests passed. The tests did not expose a "
                    "defect, so no fix was generated.")
            return result

        current_source = source_code
        current_result = result_before
        candidate_code = None
        attempts = 0

        while attempts < pipeline.MAX_REPAIR_ATTEMPTS:
            attempts += 1
            result["repair_attempts"] = attempts
            repair = repair_agent.repair_code(
                source_code=current_source,
                behavior_context=context,
                generated_tests=generated_tests,
                test_results=current_result,
                test_plan=gen_result["test_plan"],
                progress_callback=progress_callback,
            )
            result["root_cause"] = repair["root_cause"]
            result["repair_explanation"] = repair["repair_explanation"]
            candidate_code = repair["fixed_code"]

            if test_runner.compute_file_hash(test_file) != hash_before:
                raise ValueError("Generated test file changed during repair. "
                                 "Validation rejected.")

            _progress(progress_callback,
                      f"Validating the fix (attempt {attempts})…")
            after_env = temp_root / f"after_repair_attempt_{attempts}"
            after_test_file = pipeline._prepare_temp_environment(
                after_env, target_file.name, candidate_code,
                test_file.name, generated_tests)
            result_after = test_runner.run_tests(after_env, after_test_file)
            result["tests_after"] = {
                "passed": result_after["passed_count"],
                "failed": result_after["failed_count"],
            }

            if result_after["passed"]:
                result["fixed_code"] = candidate_code
                result["rows"] = build_diff_rows(source_code, candidate_code)
                result["status"] = "fixed"
                result["status_text"] = (
                    f"Fix validated: all {result_after['passed_count']} tests "
                    "pass in the temporary environment.")
                return result

            current_source = candidate_code
            current_result = result_after

        if candidate_code:
            result["fixed_code"] = candidate_code
            result["rows"] = build_diff_rows(source_code, candidate_code)
        result["status"] = "fix_failed"
        result["status_text"] = (
            "Model 2's candidate did not pass all tests after "
            f"{attempts} attempt(s). The right side shows the last "
            "candidate — it is NOT verified.")
        return result



# ---------------------------------------------------------------------------
# Background jobs: processing takes 30s-3min (several AI calls), so it
# must NOT block the browser request. The form starts a job, then polls.
# ---------------------------------------------------------------------------
_jobs = {}
_jobs_lock = threading.Lock()


def _set_job(job_id, **updates):
    with _jobs_lock:
        if job_id in _jobs:
            _jobs[job_id].update(updates)


def _get_job(job_id):
    with _jobs_lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def _run_job(job_id, code, behaviour, language="python"):
    def progress(stage):
        _set_job(job_id, stage=stage)

    def clarification_callback(blocks):
        # Pause this worker thread until the user answers (or skips)
        # in the browser. The page polls /job/<id> and sees the
        # awaiting_clarification state with the yellow blocks.
        event = threading.Event()
        _set_job(job_id, status="awaiting_clarification",
                 stage="Waiting for your input on unclear block(s)…",
                 pending=blocks, clarifications={}, event=event)
        event.wait(timeout=900)  # 15 minutes, then continue without input
        job = _get_job(job_id)
        _set_job(job_id, status="running",
                 stage="Thanks — regenerating the clarified block(s)…")
        return (job or {}).get("clarifications") or {}

    try:
        _set_job(job_id, stage="Starting…")
        result = process_code(code, behaviour, progress_callback=progress,
                              language=language,
                              clarification_callback=clarification_callback)
        _set_job(job_id, status="done", stage="Done", result=result)
    except Exception as exc:  # keep the message friendly, no stack trace in UI
        _set_job(job_id, status="error", stage="Failed",
                 error=f"{type(exc).__name__}: {exc}")


@app.route("/", methods=["GET"])
def index():
    return render_template(
        "index.html", result=None, error="", active_job_id="",
        code_value=DEMO_CODE, behaviour_value="", demo_code=DEMO_CODE,
        demo_code_js=DEMO_CODE_JS, language_value="python")


@app.route("/process", methods=["POST"])
def start_process():
    code = request.form.get("code", "")
    behaviour = request.form.get("behaviour", "")
    language = request.form.get("language", "python")
    if language not in ("python", "javascript"):
        return jsonify({"error": "Language must be Python or JavaScript."}), 400
    if not code.strip():
        return jsonify({"error": "Please paste some code first."}), 400
    if len(code) > MAX_CODE_CHARS:
        return jsonify({"error": f"Code is too large (max {MAX_CODE_CHARS} characters)."}), 400

    job_id = uuid.uuid4().hex[:12]
    with _jobs_lock:
        _jobs[job_id] = {
            "status": "running", "stage": "Starting…", "error": "",
            "result": None, "code": code, "behaviour": behaviour,
            "language": language, "pending": [], "clarifications": {},
            "event": None,
            "started": time.time(),
        }
    thread = threading.Thread(target=_run_job,
                              args=(job_id, code, behaviour, language),
                              daemon=True)
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/job/<job_id>", methods=["GET"])
def job_status(job_id):
    job = _get_job(job_id)
    if job is None:
        return jsonify({"error": "Unknown job. Please submit the code again."}), 404
    return jsonify({
        "status": job["status"],
        "stage": job["stage"],
        "error": job["error"],
        "pending": job.get("pending") or [],
        "elapsed_seconds": round(time.time() - job["started"], 1),
    })


@app.route("/clarify/<job_id>", methods=["POST"])
def clarify(job_id):
    job = _get_job(job_id)
    if job is None:
        return jsonify({"error": "Unknown job."}), 404
    if job["status"] != "awaiting_clarification":
        return jsonify({"error": "This job is not waiting for input."}), 409
    data = request.get_json(silent=True) or {}
    clarifications = data.get("clarifications") or {}
    if not isinstance(clarifications, dict):
        return jsonify({"error": "clarifications must be an object."}), 400
    _set_job(job_id, clarifications=clarifications, status="running",
             stage="Thanks — regenerating the clarified block(s)…")
    event = job.get("event")
    if event is not None:
        event.set()
    return jsonify({"ok": True})


@app.route("/result/<job_id>", methods=["GET"])
def job_result(job_id):
    job = _get_job(job_id)
    if job is None:
        return render_template(
            "index.html", result=None,
            error="That result has expired. Please submit the code again.",
            active_job_id="", code_value=DEMO_CODE, behaviour_value="",
            demo_code=DEMO_CODE, demo_code_js=DEMO_CODE_JS,
            language_value="python")
    if job["status"] == "running":
        # Still working: show the page with the live progress tracker.
        return render_template(
            "index.html", result=None, error="", active_job_id=job_id,
            code_value=job["code"], behaviour_value=job["behaviour"],
            demo_code=DEMO_CODE, demo_code_js=DEMO_CODE_JS,
            language_value=job.get("language", "python"))
    if job["status"] == "error":
        return render_template(
            "index.html", result=None, error=job["error"], active_job_id="",
            code_value=job["code"], behaviour_value=job["behaviour"],
            demo_code=DEMO_CODE, demo_code_js=DEMO_CODE_JS,
            language_value=job.get("language", "python"))
    return render_template(
        "index.html", result=job["result"], error="", active_job_id="",
        code_value=job["code"], behaviour_value=job["behaviour"],
        demo_code=DEMO_CODE, demo_code_js=DEMO_CODE_JS,
        language_value=job.get("language", "python"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)

