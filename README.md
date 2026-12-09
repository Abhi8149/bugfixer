# BugFixer Lite

**AI-Based Automated Test Generation, Bug Detection and Code Repair System**

BugFixer Lite is a small Python project that tests a program and fixes its bugs with the help of two AI models. One model writes the test cases, the tests are actually executed, and the second model fixes the code based on the real test failures. The fix is accepted only after the same tests pass on the fixed code.

---

## 1. What Is This Project?

In normal development, a programmer writes code and then writes test cases to check it. This takes time, and many times important cases are missed, like empty input, boundary values, or invalid input.

BugFixer Lite tries to automate this routine in a safe and explainable way:

1. It reads a selected code file.
2. It understands what the code should do.
3. It generates test cases automatically.
4. It runs those tests and finds real failures.
5. It sends the failures to a second AI model.
6. The second model finds the reason and prepares corrected code.
7. The corrected code is first tested in a temporary folder.
8. If all selected tests pass there, only then the fix is written into the original file.
9. A final report is generated.

**Two AI roles are used:**

| Role | Job in simple words |
|---|---|
| **Model 1 (Test Engineer)** | Reads the code and behaviour, writes test cases |
| **Pytest / Node Test Runner (Judge)** | Actually runs the tests and tells what passed and what failed |
| **Model 2 (Debugger)** | Reads the failures, finds the root cause, and prepares the fix |

The most important rule of this project is:

> **The AI does not decide success by itself. A fix is called successful only when the tests actually pass.**

---

## 2. What the System Can Do

- Test one **Python** file (`.py`) or one **JavaScript** file (`.js`) at a time.
- The file can contain multiple classes and methods.
- Understand behaviour in three ways:
  - **Manual mode:** the user gives their own executable test cases.
  - **Specification mode:** the user gives rules and examples in `behavior_spec.md`.
  - **Inference mode:** nothing is given, so the model understands from names, docstrings, comments, and structure. This mode is available for convenience, but it is the least reliable for custom business rules.
- Generate tests, run them, repair the code, and validate the repair with the **same unchanged tests**.
- Show a web page where the original code is on the left and the fixed code is on the right. Changed lines in the original are marked **red**, and changed lines in the fixed code are marked **green**.
- If some code block is not clearly understood, the web page can highlight it in **yellow** and ask the user to describe that block's behaviour. Only that block's tests are generated again.
- Create a final report in JSON and text format.

---

## 3. How to Setup and Run in Your System

### 3.1 Things You Need Before Starting

| Requirement | Why it is needed |
|---|---|
| Python 3.10 or above | Main language of the project |
| Internet connection | To call the AI models through OpenRouter |
| OpenRouter API key | For Model 1 and Model 2 |
| Node.js (optional) | Only needed if you want to test JavaScript code. It provides the built-in Node test runner |
| A code editor (VS Code is fine) | To view code, reports, and generated tests |

Check your system:

```powershell
python --version
node --version
```

The second command is needed only for JavaScript.

### 3.2 Download / Open the Project

Open the project folder in your terminal:

```powershell
cd C:\Users\abhinav\OneDrive\Desktop\Term-paper\bugfixer
```

### 3.3 Create a Virtual Environment (Recommended)

```powershell
python -m venv venv
venv\Scripts\activate
```

On Linux/Mac, activation is:

```bash
source venv/bin/activate
```

### 3.4 Install the Required Packages

```powershell
pip install -r requirements.txt
```

This installs only the required packages: `openai`, `python-dotenv`, `pytest`, `Flask`, and `coverage`.

### 3.5 Create and Fill the `.env` File

If `.env` is not already present:

```powershell
Copy-Item .env.example .env
notepad .env
```

Fill it like this:

```env
OPENROUTER_API_KEY=your_real_openrouter_key_here
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
TEST_MODEL=qwen/qwen3-coder-30b-a3b-instruct
REPAIR_MODEL=deepseek/deepseek-v4.1-flash
```

Simple meaning of these lines:

- `OPENROUTER_API_KEY` — your secret key. Never share this file and never upload it.
- `TEST_MODEL` — Model 1, used for writing tests. A fast coder model is kept here because test generation needs speed.
- `REPAIR_MODEL` — Model 2, used for finding the bug and fixing the code.

You can change the model names later. Any model ID available on OpenRouter can be used.

### 3.6 Quick Check Before the Main Run

Run the built-in unit tests. These use mocked (fake) AI replies, so they do not need internet or API balance:

```powershell
python -m pytest unit_tests/ -v
```

If these pass, the basic machinery of the project is working on your system.

---

## 4. How to Run the Project

BugFixer Lite can be run in **two ways**: from the command line, or from the web interface.

### 4.1 Run From Command Line (CLI)

For the default target file:

```powershell
python main.py
```

For your own selected file:

```powershell
python main.py path\to\your_file.py
python main.py sample_javascript\shopping_cart.js
python main.py demo\library_management.py
```

The default target can be changed from the `TARGET_FILE` setting near the top of `main.py`.

**Important note:** In the CLI flow, a successful run **fixes the target file itself**. So if you run it on a demo file that contains intentional bugs, keep a copy first, for example:

```powershell
Copy-Item demo\library_management.py demo\library_management_buggy_copy.txt
python main.py demo\library_management.py
```

To bring the buggy demo back:

```powershell
Copy-Item demo\library_management_buggy_copy.txt demo\library_management.py
```

### 4.2 Giving Behaviour or Your Own Tests (CLI)

The system automatically looks for a file named **`behavior_spec.md`** in the same folder as the target file.

An example file is already given as `behavior_spec.md.example` in the sample folders. To use it:

```powershell
Copy-Item sample_project\behavior_spec.md.example sample_project\behavior_spec.md
python main.py
```

You can write three kinds of things in `behavior_spec.md`:

1. **Rules** — what the code should do.
2. **Examples** — input and the exact expected output. These are very helpful.
3. **Your own executable test cases** — inside a code block. These tests are used **exactly as written** and become the main (must-pass) tests. Only their failures can start a repair. AI-generated tests in that run are treated as extra information only.

If there is no `behavior_spec.md`, the system automatically works in inference mode. Nothing extra has to be done.

If one of your manual tests directly opposes a clearly written rule or example, the system marks it as a **conflict** and does not change the code just to satisfy that possibly wrong test.

### 4.3 Run the Web Interface

Start the web server:

```powershell
python web_app.py
```

Then open this address in your browser:

```text
http://127.0.0.1:5000
```

Do not close the terminal while using the website. To stop the server, press `Ctrl + C` in that terminal.

**How to use the web page, step by step:**

1. Select the language: **Python** or **JavaScript**.
2. Paste your buggy code in the large code box. A small demo code is already filled; the **Load Demo Buggy Code** button brings it back.
3. The **Expected behaviour** box is optional:
   - Leave it empty → the system infers behaviour from the code.
   - Write rules and examples → those become the main source of expected behaviour.
   - Paste your own executable test cases in a code block → they become the must-pass tests.
4. Click **Process Code**.
5. Wait and watch the stage tracker (Understand → Generate Tests → Run Tests → Repair → Validate Fix). AI calls can take from 30 seconds to a few minutes.
6. If a block is unclear, a **yellow card** will appear. Write the expected behaviour for that block, or skip it. Only that block's tests are generated again.
7. On completion, you will see:
   - Number of tests, and pass/fail counts before and after repair,
   - The root cause and repair explanation,
   - Original code on the left (changed lines in **red**) and fixed code on the right (changed lines in **green**),
   - Buttons/sections to copy the fixed code and to view the generated tests and test plan.

### 4.4 Optional Settings for Large Files

These are optional and are needed only for very large files:

```powershell
# Test only selected classes (their dependencies are still given as context)
$env:TARGET_SCOPE="PricingEngine,Order"
python main.py sample_project\order_processing_system.py

# Number of parallel AI workers (default is 6)
$env:MAX_PARALLEL_CHUNKS="6"

# Do not use the test cache for one run
$env:BUGFIXER_NO_CACHE="1"
```

---

## 5. Architectural Flow of the Project

### 5.1 High-Level Flow

```text
                 ┌────────────────────┐
                 │   Target Code      │
                 │  (.py or .js file) │
                 └─────────┬──────────┘
                           │ read only
                           ▼
                 ┌────────────────────┐      ┌─────────────────────┐
                 │ Behaviour Reader   │◄─────│ behavior_spec.md    │
                 │ classes, methods,  │      │ (optional rules,    │
                 │ docstrings, hints  │      │ examples, own tests)│
                 └─────────┬──────────┘      └─────────────────────┘
                           │ behaviour context
                           ▼
                 ┌────────────────────┐
                 │ MODEL 1            │
                 │ writes test cases  │
                 │ (your manual tests │
                 │  stay primary)     │
                 └─────────┬──────────┘
                           │ test file + SHA-256 hash
                           ▼
                 ┌────────────────────┐
                 │  TEMPORARY FOLDER  │
                 │  Run 1: Pytest /   │
                 │  Node on buggy code│
                 └─────────┬──────────┘
                     failures│
                           ▼
                 ┌────────────────────┐
                 │ MODEL 2            │
                 │ root cause +       │
                 │ candidate fix      │
                 └─────────┬──────────┘
                           │ candidate
                           ▼
                 ┌────────────────────┐
                 │  TEMPORARY FOLDER  │
                 │  Run 2: SAME tests │
                 │  on candidate code │
                 └─────────┬──────────┘
                 all pass? │
                    ┌──────┴───────┐
                   YES             NO (max 2 attempts)
                    │               │
                    ▼               ▼
          Write fix into      Original file
          ORIGINAL file       left untouched
          (hash-verified)
                    │
                    ▼
                 ┌────────────────────┐
                 │  Final Report      │
                 │ reports/*.json/txt │
                 └────────────────────┘
```

### 5.2 Component Flow (Which File Does What)

```text
main.py / web_app.py  (Managers: run all steps in order)
        │
        ├──> behavior_reader.py   -> reads code structure + spec (no execution)
        ├──> test_generator.py    -> Model 1: plans, writes and validates tests
        │          │
        │          └────> llm_client.py -> OpenRouter (both models)
        ├──> test_runner.py       -> runs Pytest / Node in temp folders, hashes files
        ├──> repair_agent.py      -> Model 2: root cause + corrected code
        └──> report_generator.py  -> writes the final JSON + text reports
```

Three design rules keep this clean:

1. **Only `llm_client.py` talks to the internet.** Every other file works with simple Python values.
2. **Data flows in one direction.** Context → tests → results → fix → results → report. Nothing goes back and secretly changes an earlier stage.
3. **The original file is written at exactly one place.** That is in `main.py`, after validation, through a hash-verified write.

### 5.3 Step-by-Step Explanation of the Architecture

**Step 1 — Reading (no execution).**
`behavior_reader.py` reads the file as *structure*, not as a running program. For Python it uses the built-in `ast` module; for JavaScript it uses a small reader based on patterns and brace matching. It collects class names, method names, docstrings/JSDoc, comments, signatures and the optional specification. It also checks whether manual test cases are pasted inside the specification. Nothing is executed in this step, so even buggy code is safe to read.

**Step 2 — Test generation (Model 1).**
`test_generator.py` prepares the prompt for Model 1. The model is clearly told: understand the documented behaviour first, do not treat the current implementation as correct, and derive expected results from rules and examples — never from the buggy code's own output. For small files it can also review its own tests once. For big Python files, the work is divided into balanced chunks of roughly 300 lines, processed in parallel. Every chunk carries only the classes it actually uses as context. Generated tests are checked locally for valid syntax and allowed imports before they are accepted. Tests generated earlier for an unchanged chunk can be reused from `test_cache/`.

**Step 3 — First execution (the judge).**
`test_runner.py` executes the tests in a separate process inside a temporary folder, with a timeout. Python tests run through Pytest and JavaScript tests through Node's built-in test runner. This stage produces the honest "before repair" result. For Python, line coverage can also be measured in the same run. If coverage is low, one targeted top-up round writes tests only for the uncovered methods, and those extra tests are kept only if coverage actually improves.

**Step 4 — Repair (Model 2).**
Only real failures are sent forward. `repair_agent.py` gives Model 2 the source, the documentation context, the tests, the test reasoning and the actual failure output. Model 2 must return a root cause, a short explanation and the complete corrected file. The candidate is syntax-checked and must keep the original class names. For large files, the repair can be done class by class and then joined back into the full file.

**Step 5 — Validation and safe applying of the fix.**
The candidate is never trusted directly. It is placed in a fresh temporary folder and the *same* primary tests are run again. Before repair, a SHA-256 fingerprint of the test file is stored; it is checked again at validation time, so the judging tests cannot change in between. If all primary tests pass, the fix is written into the original target file and verified by hash. If the attempts fail, the original file remains as it was. In the web version, there is no original file, so the verified fixed code is simply shown to the user with a copy button.

**Step 6 — Report.**
`report_generator.py` writes what actually happened. The numbers in the report come from test execution, not from assumptions. If behaviour was unclear at any point, that is reported under uncertain behaviours instead of being hidden.

---

## 6. Project Structure

```text
BugFixerLite/
│
├── main.py                 CLI manager: runs the full workflow on a file
├── web_app.py              Web manager: background jobs + result pages
├── llm_client.py           Only file that talks to OpenRouter (both models)
├── behavior_reader.py      Reads code structure, docstrings and spec (AST / JS reader)
├── test_generator.py       Model 1: test plan, test code, validation, manual tests
├── test_runner.py          Runs Pytest / Node, counts results, hashes, coverage
├── repair_agent.py         Model 2: root cause + corrected code
├── report_generator.py     Writes reports/repair_report.json and .txt
│
├── templates/
│   └── index.html          Web page: input boxes, progress, red/green result
│
├── sample_project/         Complex Python demo (order processing, multiple bugs)
│   ├── order_processing_system.py
│   ├── behavior_spec.md.example
│   └── expected_bugs.md    (private answer key for your own checking)
│
├── demo/                   Medium Python demo (library management) - good for live presentation
│   ├── library_management.py
│   ├── behavior_spec.md    (behaviour + ready manual test cases)
│   └── DEMO_GUIDE.md
│
├── yellow_demo/            Billing demo with 2 intentionally unclear (yellow) blocks
├── sample_javascript/      JavaScript demo (shopping cart, Node test runner)
│
├── unit_tests/             Hand-written tests of BugFixer itself (mocked AI, run offline)
├── research_papers/        Research papers referred during development
├── reports/                Generated reports and inspectable test copies (created on runs)
├── test_cache/             Cached generated tests for unchanged chunks (auto-created)
│
├── requirements.txt        Packages to install
├── .env.example            Template for API key and model names
├── .gitignore
├── README.md               This file
└── WORKFLOW.md             Short workflow summary (quick revision version)
```

### Responsibility of Each Main File in One Line

| File | One-line job |
|---|---|
| `main.py` | Runs the whole CLI flow in order and writes the original file only after proof |
| `web_app.py` | Runs the same flow as web background jobs and serves the result pages |
| `llm_client.py` | Sends prompts to OpenRouter and returns replies; handles key, errors and empty replies |
| `behavior_reader.py` | Collects classes, methods, docstrings, comments, spec and manual tests without running code |
| `test_generator.py` | Model 1's home: prompts, chunked generation, review, validation, coverage top-ups, clarification |
| `test_runner.py` | Executes tests safely in a subprocess, counts pass/fail, computes SHA-256 hashes, collects coverage |
| `repair_agent.py` | Model 2's home: builds the repair prompt from real failures and validates the returned fix |
| `report_generator.py` | Turns the real run data into the JSON and text reports |
| `templates/index.html` | The complete web page: inputs, live progress, yellow clarification, red/green diff |

---

## 7. How to Give Behaviour (Most Important for Good Results)

The quality of generated tests depends mainly on how clearly the expected behaviour is given. This order is followed by the system:

1. Your manual test cases (strongest — they are used exactly as written)
2. Your `behavior_spec.md` rules and examples
3. Docstrings and documented examples in the code
4. Comments, type hints and signatures
5. Common programming conventions (least strong — custom business rules cannot be guessed from this)

A small example is better than a long paragraph. Writing *"10 percent discount on 100 gives 90"* removes almost all doubt for that rule. If a behaviour is written nowhere, the model has to infer it, and the result may be wrong. In such cases the system should report uncertainty instead of inventing a rule — and in the web interface it can ask you through the yellow clarification card.

---

## 8. Safety Points

- The original file is changed **only after** a candidate passes the selected tests in a temporary folder.
- The primary test file is **hash-checked** so the same tests judge both the buggy and fixed versions.
- Generated tests are checked for valid syntax and allowed imports. Dangerous imports and operations are rejected.
- Test execution happens in a subprocess with a timeout, inside temporary folders that are deleted after the run.
- The API key stays only in `.env`. It is never printed and never given to generated code.

These are basic safeguards for a trusted, educational setup. They are **not a complete security sandbox**. Run this system only on code you trust. Do not use it on unknown downloaded repositories.

---

## 9. Limitations (Stated Honestly)

- One file at a time is supported in this version. It is not a whole-repository tool.
- If no behaviour, examples or useful documentation are given, generated tests can be wrong. The system can report uncertainty, but it cannot create missing business rules.
- A fix is judged by the selected primary tests. If an important behaviour is not covered by manual tests or generated tests, that gap remains.
- A file that does not parse at all (syntax/indentation errors) is rejected at the reading stage in the current version.
- JavaScript support is simpler than Python support, especially for very large files.
- AI replies can differ slightly between runs, so test counts may change. The pass/fail pattern is the stable signal.
- Live runs need a valid OpenRouter key and internet. Only the unit tests in `unit_tests/` work fully offline.

---

## 10. Useful Commands (Quick Revision)

```powershell
pip install -r requirements.txt                  # one-time setup
python -m pytest unit_tests/ -v                  # offline check of the machinery
python main.py                                   # CLI: full flow on default target
python main.py demo\library_management.py        # CLI: medium demo (best for presentation)
python main.py sample_javascript\shopping_cart.js  # CLI: JavaScript demo
python web_app.py                                # Web: then open http://127.0.0.1:5000
```

For a detailed module-by-module explanation and viva preparation, see `WORKFLOW.md` and the project report (`BugFixer_Lite_Project_Report.docx`).

