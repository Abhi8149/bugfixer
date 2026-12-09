"""
behavior_reader.py
------------------
Module 1 helper: Behaviour Understanding Engine (data collection only).

This module does NOT call the LLM. It collects everything Model 1 needs:
source code, class/method names, docstrings, type hints, comments and an
optional user-provided behaviour specification (behavior_spec.md).

Priority of evidence (also explained to Model 1 in the prompt):
    1. Explicit user-provided specification
    2. Docstrings and documented examples
    3. README / existing tests
    4. Type hints, signatures, comments
    5. Conventional behaviour from general programming knowledge
    6. Existing implementation (supporting context only)
"""

import ast
import re
from pathlib import Path


def _extract_type_hints(node) -> list:
    """Collect simple type-hint strings from a function definition node."""
    hints = []
    for arg in node.args.args:
        if arg.annotation is not None:
            try:
                hints.append(f"{arg.arg}: {ast.unparse(arg.annotation)}")
            except Exception:
                hints.append(f"{arg.arg}: <unknown>")
    if node.returns is not None:
        try:
            hints.append(f"returns: {ast.unparse(node.returns)}")
        except Exception:
            pass
    # Default values are useful evidence too.
    defaults = node.args.defaults
    if defaults:
        for default in defaults:
            try:
                hints.append(f"default: {ast.unparse(default)}")
            except Exception:
                pass
    return hints


def _collect_comments(source_code: str) -> list:
    """Collect lines that look like comments (# ...). Simple line scan."""
    comments = []
    for line in source_code.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            comments.append(stripped)
    return comments


def _find_block_end(text: str, open_brace_index: int) -> int:
    """Return the index just past the matching closing brace."""
    depth = 0
    for index in range(open_brace_index, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return len(text)


def _preceding_jsdoc(lines, decl_index: int) -> str:
    """Return the /** ... */ block immediately above a declaration line."""
    index = decl_index - 1
    while index >= 0 and not lines[index].strip():
        index -= 1
    if index < 0 or "*/" not in lines[index]:
        return ""
    end = index
    while index >= 0 and "/**" not in lines[index]:
        index -= 1
    if index < 0:
        return ""
    block = "\n".join(lines[index:end + 1])
    cleaned = []
    for line in block.splitlines():
        text = line.strip().lstrip("/").lstrip("*").strip()
        if text:
            cleaned.append(text)
    return "\n".join(cleaned)


def _extract_javascript_structure(source_code: str) -> dict:
    """
    Lightweight JavaScript structure reader (no external parser):
    finds classes + their methods, top-level functions, JSDoc blocks
    and // comments with regular expressions and brace matching.
    Good enough for single-file classes/functions in this project.
    """
    lines = source_code.splitlines()
    classes = []
    functions = []
    all_docstrings = []
    code_chunks = []

    # Module-level doc: first block comment in the file, if any.
    module_docstring = ""
    first_block = re.search(r"/\*\*(.*?)\*/", source_code, re.DOTALL)
    if first_block:
        module_docstring = "\n".join(
            line.strip().lstrip("*").strip()
            for line in first_block.group(1).splitlines() if line.strip(" *"))
        all_docstrings.append({"where": "module", "docstring": module_docstring})

    class_pattern = re.compile(r"^(\s*)class\s+(\w+)[^{]*\{", re.MULTILINE)
    method_pattern = re.compile(
        r"^\s+(?:async\s+)?(?!if\b|for\b|while\b|switch\b|catch\b|function\b)"
        r"(\w+)\s*\(([^)]*)\)\s*\{", re.MULTILINE)
    function_pattern = re.compile(
        r"^(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)|"
        r"^(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\(([^)]*)\)\s*=>",
        re.MULTILINE)

    for match in class_pattern.finditer(source_code):
        class_name = match.group(2)
        open_brace = source_code.find("{", match.start())
        end = _find_block_end(source_code, open_brace)
        segment = source_code[match.start():end]
        decl_line = source_code[:match.start()].count("\n")
        class_doc = _preceding_jsdoc(lines, decl_line)

        methods = []
        for method_match in method_pattern.finditer(segment):
            method_name = method_match.group(1)
            method_line = segment[:method_match.start()].count("\n")
            absolute_line = decl_line + method_line
            methods.append({
                "name": method_name,
                "docstring": _preceding_jsdoc(lines, absolute_line),
                "type_hints": [],
                "signature": f"{method_name}({method_match.group(2).strip()})",
            })
            if methods[-1]["docstring"]:
                all_docstrings.append({
                    "where": f"{class_name}.{method_name}",
                    "docstring": methods[-1]["docstring"],
                })
        classes.append({"name": class_name, "docstring": class_doc,
                        "methods": methods})
        if class_doc:
            all_docstrings.append({"where": f"class {class_name}",
                                   "docstring": class_doc})
        code_chunks.append({"name": class_name, "kind": "class", "code": segment})

    # Top-level functions (skip lines already inside a class segment).
    class_ranges = []
    for match in class_pattern.finditer(source_code):
        open_brace = source_code.find("{", match.start())
        class_ranges.append((match.start(), _find_block_end(source_code, open_brace)))
    for match in function_pattern.finditer(source_code):
        if any(start <= match.start() < end for start, end in class_ranges):
            continue
        name = match.group(1) or match.group(3)
        args = match.group(2) or match.group(4) or ""
        if not name:
            continue
        open_brace = source_code.find("{", match.start())
        if open_brace == -1:
            segment = match.group(0)
        else:
            segment = source_code[match.start():_find_block_end(source_code, open_brace)]
        decl_line = source_code[:match.start()].count("\n")
        functions.append({
            "name": name,
            "docstring": _preceding_jsdoc(lines, decl_line),
            "type_hints": [],
            "signature": f"{name}({args.strip()})",
        })
        code_chunks.append({"name": name, "kind": "function", "code": segment})

    first_decl = min([m.start() for m in class_pattern.finditer(source_code)]
                     + [len(source_code)])
    header_code = source_code[:first_decl].strip()

    comments = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("//"):
            comments.append(stripped)

    return {
        "module_docstring": module_docstring,
        "classes": classes,
        "functions": functions,
        "docstrings": all_docstrings,
        "comments": comments,
        "header_code": header_code,
        "code_chunks": code_chunks,
    }


def understand_behavior(source_file, specification_file=None) -> dict:
    """
    Collect behaviour information for a Python source file.

    Args:
        source_file: path to the target .py file.
        specification_file: optional path to behavior_spec.md.
            If None, we look for behavior_spec.md next to the source file.

    Returns:
        A dictionary (behavior_context) with everything Model 1 needs.
    """
    source_path = Path(source_file)
    if not source_path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    source_code = source_path.read_text(encoding="utf-8")

    # Language is decided by file extension. JavaScript uses the
    # lightweight regex/brace reader above; Python uses AST below.
    language = ("javascript"
                if source_path.suffix.lower() in (".js", ".mjs", ".cjs")
                else "python")
    _js_structure = (_extract_javascript_structure(source_code)
                     if language == "javascript" else None)

    # Parse with AST to understand structure (no code is executed here).
    # For JavaScript we parse an empty module here and take the real
    # structure from _js_structure instead.
    try:
        tree = ast.parse(source_code if language == "python" else "")
    except SyntaxError as error:
        raise ValueError(f"Source file has a syntax error: {error}") from error

    module_docstring = ast.get_docstring(tree) or ""

    classes = []
    functions = []
    all_docstrings = []
    if module_docstring:
        all_docstrings.append({"where": "module", "docstring": module_docstring})

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            class_info = {
                "name": node.name,
                "docstring": ast.get_docstring(node) or "",
                "methods": [],
            }
            if class_info["docstring"]:
                all_docstrings.append(
                    {"where": f"class {node.name}", "docstring": class_info["docstring"]}
                )
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    method_info = {
                        "name": item.name,
                        "docstring": ast.get_docstring(item) or "",
                        "type_hints": _extract_type_hints(item),
                        "signature": _build_signature(item),
                        "start_line": item.lineno,
                        "end_line": item.end_lineno or item.lineno,
                        "code": ast.get_source_segment(source_code, item) or "",
                    }
                    class_info["methods"].append(method_info)
                    if method_info["docstring"]:
                        all_docstrings.append(
                            {
                                "where": f"{node.name}.{item.name}",
                                "docstring": method_info["docstring"],
                            }
                        )
            classes.append(class_info)

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_info = {
                "name": node.name,
                "docstring": ast.get_docstring(node) or "",
                "type_hints": _extract_type_hints(node),
                "signature": _build_signature(node),
                "start_line": node.lineno,
                "end_line": node.end_lineno or node.lineno,
                "code": ast.get_source_segment(source_code, node) or "",
            }
            functions.append(func_info)
            if func_info["docstring"]:
                all_docstrings.append(
                    {"where": f"function {node.name}", "docstring": func_info["docstring"]}
                )

    # JavaScript: take the structure collected by the JS reader.
    if _js_structure is not None:
        module_docstring = _js_structure["module_docstring"]
        classes = _js_structure["classes"]
        functions = _js_structure["functions"]
        all_docstrings = _js_structure["docstrings"]

    comments = (_js_structure["comments"] if _js_structure is not None
                else _collect_comments(source_code))

    # --- Code chunks (used for token-efficient, class-wise prompts) -------
    # Split the file into: one header chunk (imports/constants/module
    # docstring) + one chunk per top-level class or function. This lets
    # test_generator send only the relevant class to the model instead
    # of re-sending the whole file for every class.
    code_chunks = []
    header_segments = []
    for node in tree.body:
        segment = ast.get_source_segment(source_code, node) or ""
        if isinstance(node, ast.ClassDef):
            code_chunks.append({"name": node.name, "kind": "class", "code": segment})
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            code_chunks.append({"name": node.name, "kind": "function", "code": segment})
        else:
            if segment.strip():
                header_segments.append(segment)
    header_code = "\n\n".join(header_segments)
    if _js_structure is not None:
        code_chunks = _js_structure["code_chunks"]
        header_code = _js_structure["header_code"]

    # --- Optional behaviour specification ---------------------------------
    spec_path = None
    spec_text = ""
    specification_available = False

    if specification_file is not None:
        candidate = Path(specification_file)
        if candidate.exists():
            spec_path = candidate
    else:
        # Default location: behavior_spec.md next to the source file.
        candidate = source_path.parent / "behavior_spec.md"
        if candidate.exists():
            spec_path = candidate

    if spec_path is not None:
        spec_text = spec_path.read_text(encoding="utf-8")
        specification_available = True

    # --- Manual test cases pasted inside the specification ---------------
    # Users may paste EXECUTABLE tests in fenced code blocks inside
    # behavior_spec.md. Those blocks are extracted verbatim (never
    # rewritten by the AI) and run as the must-pass primary suite.
    manual_test_code = ""
    manual_test_count = 0
    if spec_text:
        blocks = re.findall(
            r"```(?:python|javascript|js)?\s*\n(.*?)```",
            spec_text, re.DOTALL | re.IGNORECASE)
        test_blocks = [
            block.strip() for block in blocks
            if "def test_" in block or "test(" in block or "it(" in block
        ]
        if test_blocks:
            manual_test_code = "\n\n".join(test_blocks)
            if language == "javascript":
                manual_test_count = len(
                    re.findall(r"(?m)^\s*(?:test|it)\s*\(", manual_test_code))
            else:
                manual_test_count = manual_test_code.count("def test_")

    # Mode A vs Mode B.
    if specification_available:
        behaviour_mode = "specification"
    else:
        behaviour_mode = "documentation_inference"

    # Look for a README or existing tests nearby (light context only).
    extra_docs = []
    parent = source_path.parent
    for name in ("README.md", "readme.md"):
        readme = parent / name
        if readme.exists():
            extra_docs.append({"file": str(readme), "content": readme.read_text(encoding="utf-8")[:4000]})
            break
    # Also check project root README (one level up).
    if not extra_docs:
        root_readme = parent.parent / "README.md"
        if root_readme.exists():
            extra_docs.append({"file": str(root_readme), "content": root_readme.read_text(encoding="utf-8")[:4000]})

    context = {
        "source_file": str(source_path),
        "source_code": source_code,
        "language": language,
        "module_name": source_path.stem,
        "module_docstring": module_docstring,
        "classes": classes,
        "functions": functions,
        "docstrings": all_docstrings,
        "comments": comments,
        "specification_available": specification_available,
        "specification_file": str(spec_path) if spec_path else None,
        "specification_text": spec_text,
        "manual_test_code": manual_test_code,
        "manual_tests_available": bool(manual_test_code),
        "manual_test_count": manual_test_count,
        "behaviour_mode": behaviour_mode,
        "extra_docs": extra_docs,
        "header_code": header_code,
        "code_chunks": code_chunks,
    }
    return context


def _build_signature(node) -> str:
    """Build a readable signature string like: add_item(self, name, price, quantity=1)"""
    try:
        args = ast.unparse(node.args)
        return f"{node.name}({args})"
    except Exception:
        return f"{node.name}(...)"


def format_behavior_context(context: dict, include_source: bool = True) -> str:
    """
    Turn the collected dictionary into readable text for the LLM prompt.
    Used by test_generator.py and repair_agent.py.

    include_source=False gives the TOKEN-EFFICIENT form: specification,
    signatures and docstring index WITHOUT the full source code. Callers
    that attach the source (or a class chunk of it) separately should
    use include_source=False so the source is never sent twice.
    """
    lines = []
    lines.append(f"TARGET FILE: {context.get('source_file')}")
    lines.append(f"LANGUAGE: {context.get('language', 'python')}")
    lines.append(f"MODULE NAME: {context.get('module_name')}")
    lines.append(f"BEHAVIOUR MODE: {context.get('behaviour_mode')}")
    lines.append(f"SPECIFICATION AVAILABLE: {context.get('specification_available')}")

    if context.get("specification_available"):
        lines.append("\n--- USER-PROVIDED BEHAVIOUR SPECIFICATION (highest priority) ---")
        lines.append(context.get("specification_text", ""))
    else:
        lines.append("\n--- NO USER SPECIFICATION: infer behaviour from docs below ---")

    if include_source:
        lines.append("\n--- SOURCE CODE ---")
        lines.append(context.get("source_code", ""))

    lines.append("\n--- STRUCTURE (from AST) ---")
    for cls in context.get("classes", []):
        lines.append(f"Class: {cls['name']}")
        if cls.get("docstring"):
            lines.append(f"  Class docstring: {cls['docstring']}")
        for method in cls.get("methods", []):
            lines.append(f"  Method: {method['signature']}")
            if method.get("docstring"):
                lines.append(f"    Docstring: {method['docstring']}")
            if method.get("type_hints"):
                lines.append(f"    Type hints/defaults: {', '.join(method['type_hints'])}")
    for func in context.get("functions", []):
        lines.append(f"Function: {func['signature']}")
        if func.get("docstring"):
            lines.append(f"  Docstring: {func['docstring']}")

    if context.get("comments"):
        lines.append("\n--- COMMENTS ---")
        for comment in context["comments"]:
            lines.append(comment)

    for doc in context.get("extra_docs", []):
        lines.append(f"\n--- EXTRA DOC: {doc['file']} ---")
        lines.append(doc["content"])

    return "\n".join(lines)


def format_compact_index(context: dict) -> str:
    """
    Very small context for chunked/repair prompts: the specification
    (highest-value text, kept verbatim) + one line per class/method
    signature. No source code, no repeated docstrings.
    """
    lines = []
    lines.append(f"MODULE: {context.get('module_name')}")
    if context.get("specification_available"):
        lines.append("--- USER SPECIFICATION (highest priority) ---")
        lines.append(context.get("specification_text", ""))
    for cls in context.get("classes", []):
        lines.append(f"Class {cls['name']}:")
        for method in cls.get("methods", []):
            lines.append(f"  - {method['signature']}")
    for func in context.get("functions", []):
        lines.append(f"Function {func['signature']}")
    return "\n".join(lines)


def get_code_chunk(context: dict, name: str) -> str:
    """Return the source segment for one class/function name ('' if none)."""
    for chunk in context.get("code_chunks", []):
        if chunk["name"] == name:
            return chunk["code"]
    return ""
