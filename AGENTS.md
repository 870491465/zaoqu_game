# Repository Guidelines

## Project Structure & Module Organization

- `app.py` is the application entry point. It hosts the local HTTP API, SQLite persistence, background production workflow, Playwright checks, and optional pywebview shell.
- `web/index.html` is the live desktop UI; `web/demo.html` is a standalone interaction prototype. Both keep CSS and JavaScript inline.
- `docs/Zaoqu-Desktop-PRD.md` records the product requirements. Update it when behavior or workflow scope changes.
- `requirements.txt` contains the minimal Python runtime dependencies. `Start-Studio.cmd` creates `.venv`, installs Chromium, and launches the app.

Do not commit generated state from `.venv` or the runtime data directory. By default, application data is stored under `%LOCALAPPDATA%\ZaoquStudio`; `STUDIO_DATA` overrides it.

## Build, Test, and Development Commands

Run commands from the repository root on Windows:

- `Start-Studio.cmd`: bootstrap dependencies and open the native desktop shell.
- `Start-Studio.cmd --browser`: run without pywebview; open `http://127.0.0.1:8765` manually.
- `.venv\Scripts\python.exe app.py --browser`: start an already-bootstrapped environment.
- `.venv\Scripts\python.exe -m py_compile app.py`: perform a quick Python syntax check.

There is no separate compile or frontend build step; the server reads files directly from `web/`.

## Coding Style & Naming Conventions

Use four spaces for Python, standard-library imports before third-party imports, `snake_case` for functions and variables, and `UPPER_CASE` for module constants. Prefer `pathlib.Path` for filesystem work and explicit UTF-8 when reading or writing text.

Keep frontend code dependency-free and consistent with the existing compact style. Use `camelCase` for JavaScript functions and state, kebab-case for CSS classes, semantic HTML, and escaped text for any generated markup.

## Testing Guidelines

Tests use the standard-library `unittest` runner; no coverage target is configured. Run `.venv\Scripts\python.exe -m unittest discover -s tests`. Also run the syntax check and launch browser mode. Exercise affected API/UI flows and confirm ports 8765 and 8766 work. Changes to production orchestration should verify generated logs, screenshots, and build artifacts using a disposable Cocos project.

Place Python tests in `tests/` and name them `test_*.py`.

## Commit & Pull Request Guidelines

Git history is not included in this repository snapshot. Use short, imperative commit subjects, optionally scoped, such as `fix(api): reject invalid artifact paths`. Keep commits focused.

Pull requests should explain the user-visible outcome, validation performed, and configuration impacts. Link the relevant issue or PRD section, and include screenshots or a short recording for changes under `web/`.
