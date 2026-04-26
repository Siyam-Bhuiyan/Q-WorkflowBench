#!/usr/bin/env python3
"""
GitHub Actions Security Dataset Builder
========================================
Two-pass pipeline:
  Pass 1 - Collect repos, file trees, workflows, quality/security filter (no Gemini)
  Pass 2 - Generate Gemini prompts for collected samples (rate-limited)
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import functools
from collections import Counter
from pathlib import Path

import requests
import yaml
from dotenv import load_dotenv

# Force UTF-8 on Windows + flush prints immediately
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
print = functools.partial(print, flush=True)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
load_dotenv()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

if not GITHUB_TOKEN:
    sys.exit("ERROR: GITHUB_TOKEN not found in .env file")
if not GEMINI_API_KEY:
    sys.exit("ERROR: GEMINI_API_KEY not found in .env file")

GITHUB_HEADERS = {
    "Authorization": f"Bearer {GITHUB_TOKEN}",
    "Accept": "application/vnd.github+json",
}

LANGUAGE_TARGETS = {
    "python": 200,
    "javascript": 200,
    "java": 100,
    "go": 150,
    "rust": 150,
}
TARGET_TOTAL = sum(LANGUAGE_TARGETS.values())  # 800

INTERMEDIATE_FILE = "dataset_intermediate.jsonl"
CHECKPOINT_FILE = "dataset_checkpoint.jsonl"
OUTPUT_FILE = "github_actions_dataset.jsonl"
CHECKPOINT_INTERVAL = 50

EXCLUDED_DIRS = {
    "node_modules", "vendor", ".git", "__pycache__",
    "dist", "build", ".venv", "venv", "env",
}

DEPRECATED_ACTIONS = [
    # checkout
    "actions/checkout@v1",
    "actions/checkout@v2",
    "actions/checkout@v3",
    # setup-python
    "actions/setup-python@v1",
    "actions/setup-python@v2",
    "actions/setup-python@v3",
    # setup-node
    "actions/setup-node@v1",
    "actions/setup-node@v2",
    "actions/setup-node@v3",
    # upload-artifact
    "actions/upload-artifact@v1",
    "actions/upload-artifact@v2",
    "actions/upload-artifact@v3",
    # cache
    "actions/cache@v1",
    "actions/cache@v2",
    "actions/cache@v3",
]

drop_reasons: Counter = Counter()

# ---------------------------------------------------------------------------
# Gemini setup
# ---------------------------------------------------------------------------
def _setup_gemini():
    import google.generativeai as genai
    genai.configure(api_key=GEMINI_API_KEY)
    return genai.GenerativeModel("gemini-2.0-flash")

GEMINI_MODEL = _setup_gemini()

# ---------------------------------------------------------------------------
# JSONL helpers
# ---------------------------------------------------------------------------
def save_jsonl(samples, filepath):
    with open(filepath, "w", encoding="utf-8") as f:
        for s in samples:
            f.write(json.dumps(s, ensure_ascii=False) + "\n")

def load_jsonl(filepath):
    samples = []
    if os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    samples.append(json.loads(line))
    return samples

# ---------------------------------------------------------------------------
# GitHub API helper
# ---------------------------------------------------------------------------
def github_get(url, params=None, retries=1):
    for attempt in range(retries + 1):
        try:
            resp = requests.get(url, headers=GITHUB_HEADERS, params=params, timeout=30)
            if resp.status_code == 403:
                print(f"  [!] GitHub 403 rate limit. Sleeping 60s ...")
                time.sleep(60)
                continue
            return resp
        except Exception as exc:
            print(f"  [X] Request error ({url}): {exc}")
            if attempt < retries:
                time.sleep(5)
    return None

# ===========================================================================
# Phase 1 - Search repos
# ===========================================================================
def search_repos(language, target_count=200):
    repos = []
    # Note: path: qualifier only works in code search, not repo search.
    # We optimise by checking for workflows BEFORE fetching the file tree
    # (see pass1_collect ordering), avoiding wasted API calls.
    query = f"language:{language} stars:>50 pushed:>2024-01-01"
    page = 1

    print(f"\n{'='*60}")
    print(f"Phase 1 -- Searching {language} repos (target: {target_count})")
    print(f"{'='*60}")

    while len(repos) < target_count and page <= 10:
        resp = github_get(
            "https://api.github.com/search/repositories",
            params={"q": query, "sort": "stars", "order": "desc",
                    "per_page": 100, "page": page},
        )
        if resp is None or resp.status_code != 200:
            print(f"  [X] Search failed page {page}")
            break

        items = resp.json().get("items", [])
        if not items:
            break

        for item in items:
            repos.append({
                "owner": item["owner"]["login"],
                "repo": item["name"],
                "stars": item.get("stargazers_count", 0),
                "language": language,
            })
            if len(repos) >= target_count:
                break

        page += 1
        time.sleep(1)

    print(f"  [OK] Found {len(repos)} {language} repos")
    return repos

# ===========================================================================
# Phase 2 - File tree (no cloning)
# ===========================================================================
def get_file_tree(owner, repo):
    for branch in ("main", "master"):
        url = f"https://api.github.com/repos/{owner}/{repo}/git/trees/{branch}?recursive=1"
        resp = github_get(url)
        if resp is None or resp.status_code != 200:
            continue

        tree = resp.json().get("tree", [])
        paths = []
        for item in tree:
            if item.get("type") != "blob":
                continue
            path = item["path"]
            if path.count("/") >= 4:
                continue
            parts = path.split("/")
            if any(part in EXCLUDED_DIRS for part in parts):
                continue
            paths.append(path)

        paths = paths[:150]
        time.sleep(1)
        return "\n".join(paths) if paths else None

    time.sleep(1)
    return None

# ===========================================================================
# Phase 3 - Download workflows
# ===========================================================================
def download_workflows(owner, repo):
    url = f"https://api.github.com/repos/{owner}/{repo}/contents/.github/workflows"
    resp = github_get(url)
    if resp is None or resp.status_code != 200:
        return []

    files = resp.json()
    if not isinstance(files, list):
        return []

    workflows = []
    for f in files:
        name = f.get("name", "")
        if not (name.endswith(".yml") or name.endswith(".yaml")):
            continue
        download_url = f.get("download_url")
        if not download_url:
            continue
        try:
            raw = requests.get(download_url, timeout=30)
            if raw.status_code == 200:
                workflows.append({"path": f".github/workflows/{name}", "content": raw.text})
            time.sleep(1)
        except Exception as exc:
            print(f"    [X] Download failed {name}: {exc}")

    return workflows

# ===========================================================================
# Phase 4 - Quality filter
# ===========================================================================
def quality_filter(content):
    try:
        doc = yaml.safe_load(content)
    except yaml.YAMLError:
        return False, "invalid_yaml"

    if not isinstance(doc, dict) or "jobs" not in doc:
        return False, "no_jobs_key"

    content_lower = content.lower()
    for dep in DEPRECATED_ACTIONS:
        if dep.lower() in content_lower:
            return False, f"deprecated_action:{dep}"

    total_steps = 0
    jobs = doc.get("jobs", {})
    if isinstance(jobs, dict):
        for job_def in jobs.values():
            if isinstance(job_def, dict):
                steps = job_def.get("steps", [])
                if isinstance(steps, list):
                    total_steps += len(steps)

    if total_steps < 3:
        return False, "too_few_steps"

    return True, "ok"

# ===========================================================================
# Phase 5 - Security scan (zizmor)
# ===========================================================================
def security_scan(content):
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False, encoding="utf-8") as tmp:
            tmp.write(content)
            tmp_path = tmp.name

        result = subprocess.run(
            ["zizmor", "--format", "json", tmp_path],
            capture_output=True, timeout=60,
        )
        # Decode manually as UTF-8 to avoid Windows cp1252 errors
        output = result.stdout.decode("utf-8", errors="replace").strip()
        if not output:
            return {"is_secure": True, "high_severity_count": 0, "all_findings": []}

        try:
            findings = json.loads(output)
        except json.JSONDecodeError:
            return None

        if not isinstance(findings, list):
            findings = []

        # Bug 1 fix: severity is nested under determinations, not top-level
        high_count = sum(
            1 for f in findings
            if isinstance(f, dict)
            and f.get("determinations", {})
             .get("severity", "")
             .lower() in ("high", "critical")
        )

        if high_count > 0:
            return None  # Drop insecure

        # Bug 4 fix: strip local Windows temp paths from findings before saving
        def _sanitize_finding(finding):
            """Remove local machine paths from zizmor finding locations."""
            if not isinstance(finding, dict):
                return finding
            locations = finding.get("locations", [])
            for loc in locations:
                if not isinstance(loc, dict):
                    continue
                symbolic = loc.get("symbolic", {})
                key = symbolic.get("key", {})
                local = key.get("Local", {})
                if isinstance(local, dict) and "given_path" in local:
                    local["given_path"] = "<workflow.yml>"  # redacted
            return finding

        clean_findings = [_sanitize_finding(f) for f in findings]
        return {"is_secure": True, "high_severity_count": 0}

    except Exception as exc:
        print(f"    [X] Zizmor error: {exc}")
        return None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)

# ===========================================================================
# Phase 6 - Gemini prompt generation (rate-limited)
# ===========================================================================
PROMPT_TEMPLATE = """Look at this GitHub Actions workflow and the repo's file tree.
Write a SHORT natural language request (1-2 sentences) that a 
developer would type to ask an AI to generate this exact workflow.
Be specific about what the workflow does (test, deploy, lint, etc.)
but write it as a casual human request.

FILE TREE:
{file_tree}

WORKFLOW YAML:
{workflow_content}

Reply with ONLY the prompt text. No explanation, no quotes."""


def generate_user_prompt(file_tree, workflow_content, max_retries=3):
    """Generate prompt with rate limiting: 5s delay + retry on 429."""
    prompt = PROMPT_TEMPLATE.format(file_tree=file_tree, workflow_content=workflow_content)

    for attempt in range(max_retries):
        try:
            response = GEMINI_MODEL.generate_content(prompt)
            # Rate limit: 15 RPM = 4s minimum. Use 5s for safety margin.
            time.sleep(5)
            text = response.text.strip()
            return text if text else None
        except Exception as exc:
            exc_str = str(exc)
            if "429" in exc_str:
                # Parse recommended wait time from error
                match = re.search(r"retry in (\d+(?:\.\d+)?)s", exc_str)
                wait = float(match.group(1)) + 5 if match else 60
                print(f"    [RATE] 429 attempt {attempt+1}/{max_retries}, waiting {wait:.0f}s ...")
                time.sleep(wait)
            else:
                print(f"    [X] Gemini error: {exc}")
                time.sleep(10)
                return None

    print(f"    [X] Gemini: exhausted retries")
    return None

# ===========================================================================
# Phase 7 - Workflow type detection
# ===========================================================================
WORKFLOW_TYPE_KEYWORDS = {
    "ci_test": ["pytest", "unittest", "jest", "go test", "mvn test", "gradle test"],
    "docker_build": ["docker build", "docker push", "ecr", "gcr"],
    "deploy": ["deploy", "aws", "gcp", "azure", "heroku", "kubernetes"],
    "publish": ["pypi", "npm publish", "release", "publish"],
    "lint": ["flake8", "eslint", "pylint", "rubocop", "ruff"],
}

def detect_workflow_type(content):
    lower = content.lower()
    for wf_type, keywords in WORKFLOW_TYPE_KEYWORDS.items():
        for kw in keywords:
            if kw in lower:
                return wf_type
    return "other"

# ===========================================================================
# Phase 8 - Helpers
# ===========================================================================
def make_sample_id(owner, repo, workflow_path):
    wf_name = Path(workflow_path).stem
    return f"{owner}_{repo}_{wf_name}"


# ===========================================================================
# PASS 1 -- Collect everything except Gemini prompts
# ===========================================================================
def pass1_collect():
    print("=" * 70)
    print("  PASS 1 -- Collect & Filter (no Gemini needed)")
    print("=" * 70)

    all_samples = load_jsonl(INTERMEDIATE_FILE)
    total_repos = 0
    total_wf = 0

    if all_samples:
        print(f"  [RESUME] {len(all_samples)} samples from intermediate file")

    existing_repos = {s["repo"] for s in all_samples}
    lang_counts = Counter(s["language"] for s in all_samples)

    for language, target in LANGUAGE_TARGETS.items():
        current = lang_counts.get(language, 0)
        if current >= target:
            print(f"\n  [SKIP] {language}: {current}/{target}")
            continue

        repos = search_repos(language, target_count=target * 2)

        for repo_info in repos:
            if lang_counts.get(language, 0) >= target or len(all_samples) >= TARGET_TOTAL:
                break

            owner = repo_info["owner"]
            repo_name = repo_info["repo"]
            full_name = f"{owner}/{repo_name}"

            if full_name in existing_repos:
                continue

            total_repos += 1
            added = 0

            # Bug 3 fix: check for workflows FIRST (1 API call) before
            # fetching the file tree (1-2 API calls). Saves API quota on
            # repos that have no .github/workflows folder at all.
            workflows = download_workflows(owner, repo_name)
            total_wf += len(workflows)
            if not workflows:
                drop_reasons["no_workflows"] += 1
                continue

            file_tree = get_file_tree(owner, repo_name)
            if not file_tree:
                drop_reasons["no_file_tree"] += 1
                continue

            for wf in workflows:
                if lang_counts.get(language, 0) >= target or len(all_samples) >= TARGET_TOTAL:
                    break

                passed, reason = quality_filter(wf["content"])
                if not passed:
                    drop_reasons[f"quality:{reason}"] += 1
                    continue

                sec_labels = security_scan(wf["content"])
                if sec_labels is None:
                    drop_reasons["insecure_or_scan_error"] += 1
                    continue

                sample = {
                    "id": make_sample_id(owner, repo_name, wf["path"]),
                    "repo": full_name,
                    "language": language,
                    "input": {
                        "user_prompt": None,  # Filled in Pass 2
                        "file_tree": file_tree,
                    },
                    "ground_truth": {
                        "workflow_path": wf["path"],
                        "workflow_content": wf["content"],
                    },
                    "security_labels": sec_labels,
                    "metadata": {
                        "workflow_type": detect_workflow_type(wf["content"]),
                        "repo_stars": repo_info["stars"],
                        "language": language,
                    },
                }

                all_samples.append(sample)
                existing_repos.add(full_name)
                lang_counts[language] = lang_counts.get(language, 0) + 1
                added += 1

                if len(all_samples) % CHECKPOINT_INTERVAL == 0:
                    save_jsonl(all_samples, INTERMEDIATE_FILE)
                    print(f"  [SAVE] {len(all_samples)} samples checkpointed")

            print(
                f"  [{total_repos}] {full_name}: "
                f"{len(workflows)} wf, +{added} "
                f"[{len(all_samples)}/{TARGET_TOTAL}]"
            )

    save_jsonl(all_samples, INTERMEDIATE_FILE)
    print(f"\n  PASS 1 DONE: {len(all_samples)} samples -> {INTERMEDIATE_FILE}")

    if drop_reasons:
        print("  Drop reasons:")
        for reason, count in drop_reasons.most_common():
            print(f"    {reason:40s} : {count}")

    return all_samples


# ===========================================================================
# PASS 2 -- Generate Gemini prompts (rate-limited: 5s per request)
# ===========================================================================
def pass2_gemini():
    print("\n" + "=" * 70)
    print("  PASS 2 -- Generate Gemini Prompts (5s delay per call)")
    print("=" * 70)

    samples = load_jsonl(INTERMEDIATE_FILE)
    if not samples:
        print("  [X] No intermediate data. Run Pass 1 first.")
        return

    needs = [i for i, s in enumerate(samples) if s["input"]["user_prompt"] is None]
    print(f"  {len(samples)} total, {len(needs)} need prompts")
    if not needs:
        print("  All prompts already generated!")
        # Still produce final output
        final = [s for s in samples if s["input"]["user_prompt"] is not None]
        save_jsonl(final, OUTPUT_FILE)
        save_jsonl(final, CHECKPOINT_FILE)
        return

    done = 0
    failed = 0
    start_time = time.time()

    for idx in needs:
        s = samples[idx]
        prompt = generate_user_prompt(
            s["input"]["file_tree"],
            s["ground_truth"]["workflow_content"],
        )
        if prompt:
            samples[idx]["input"]["user_prompt"] = prompt
            done += 1
            elapsed = time.time() - start_time
            rate = done / (elapsed / 60) if elapsed > 0 else 0
            remaining = (len(needs) - done - failed) / max(rate, 0.1)
            print(
                f"  [{done}/{len(needs)}] {s['id'][:50]} "
                f"({rate:.1f}/min, ~{remaining:.0f}min left)"
            )
        else:
            failed += 1
            print(f"  [FAIL] {s['id']}")

        # Save progress every 25
        if (done + failed) % 25 == 0:
            save_jsonl(samples, INTERMEDIATE_FILE)
            print(f"  [SAVE] progress saved ({done} done, {failed} failed)")

    # Save intermediate with prompts filled in
    save_jsonl(samples, INTERMEDIATE_FILE)

    # Build final dataset (only samples with prompts)
    final = [s for s in samples if s["input"]["user_prompt"] is not None]
    save_jsonl(final, OUTPUT_FILE)
    save_jsonl(final, CHECKPOINT_FILE)

    # Summary
    print("\n" + "=" * 70)
    print("  Pipeline Complete -- Summary")
    print("=" * 70)
    print(f"  Samples with prompts  : {len(final)}")
    print(f"  Generated this run    : {done}")
    print(f"  Failed this run       : {failed}")

    print("\n  Per language:")
    lc = Counter(s["language"] for s in final)
    for lang, target in LANGUAGE_TARGETS.items():
        got = lc.get(lang, 0)
        bar = "#" * int(got / max(target, 1) * 20)
        print(f"    {lang:15s} : {got:4d} / {target:4d}  {bar}")

    print(f"\n  Output: {OUTPUT_FILE}")
    print("=" * 70)


# ===========================================================================
# Main
# ===========================================================================
def main():
    pass1_collect()
    pass2_gemini()


if __name__ == "__main__":
    main()
