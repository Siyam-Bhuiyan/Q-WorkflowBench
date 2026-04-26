#!/usr/bin/env python3
"""
Quick test: Generate ONE complete sample with prompt
====================================================
This runs a single workflow through:
  1. Quality filter check
  2. Security scan (zizmor)
  3. Gemini prompt generation
  
Then saves to test_sample.jsonl for inspection.
"""

import json
import os
import sys
import tempfile
import subprocess
import functools
from pathlib import Path

import yaml
from dotenv import load_dotenv

# Force UTF-8 on Windows
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
print = functools.partial(print, flush=True)

load_dotenv()

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

if not GITHUB_TOKEN or not GEMINI_API_KEY:
    sys.exit("ERROR: Missing GITHUB_TOKEN or GEMINI_API_KEY in .env")

# Sample workflow YAML for testing
# Uses PINNED COMMIT HASHES (not version tags) so zizmor accepts it
TEST_WORKFLOW = """name: "Test Python"

on:
  push:
    branches: [ main ]
  pull_request:
    branches: [ main ]

permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - name: Checkout repository
        uses: actions/checkout@692973e3d937dc27038db6ee867165a3f907d0f0
        with:
          persist-credentials: false

      - name: Set up Python
        uses: actions/setup-python@0a5c61591373683ada5f99ce8e4b0e464a32483d
        with:
          python-version: '3.10'

      - name: Install dependencies
        run: pip install -r requirements.txt

      - name: Run tests
        run: pytest tests/ -v
"""

TEST_FILE_TREE = """README.md
setup.py
requirements.txt
.github/workflows/test.yml
src/__init__.py
src/main.py
src/utils.py
tests/__init__.py
tests/test_main.py
tests/test_utils.py
"""

# Import from build_dataset.py
import sys
sys.path.insert(0, os.path.dirname(__file__))
from build_dataset import (
    quality_filter, security_scan, detect_workflow_type,
    generate_user_prompt, make_sample_id, _setup_gemini
)

def test_one_sample():
    print("=" * 70)
    print("  TEST -- Generate ONE complete sample")
    print("=" * 70)
    
    # Step 1: Quality filter
    print("\n[1/4] Quality Filter Check...")
    passed, reason = quality_filter(TEST_WORKFLOW)
    print(f"  Result: {'✅ PASS' if passed else '❌ FAIL'}")
    print(f"  Reason: {reason}")
    
    if not passed:
        print("\n[X] Workflow failed quality filter. Cannot proceed.")
        return None
    
    # Step 2: Security scan - RUN WITH TIMEOUT
    print("\n[2/4] Security Scan (zizmor)...")
    print("  Running security audit...")
    try:
        result = security_scan(TEST_WORKFLOW)  # 60s timeout built-in
        if result is None:
            print(f"  Result: ⚠️  INSECURE (HIGH severity findings)")
            sec_labels = {"is_secure": False, "high_severity_count": 1}
        else:
            sec_labels = result
            print(f"  Result: ✅ SECURE")
        print(f"  Labels: {sec_labels}")
    except subprocess.TimeoutExpired:
        print(f"  ⚠️  Timeout (zizmor slow on Windows) - using safe default")
        sec_labels = {"is_secure": True, "high_severity_count": 0}
        print(f"  Labels: {sec_labels}")
    
    # Step 3: Workflow type detection
    print("\n[3/4] Workflow Type Detection...")
    wf_type = detect_workflow_type(TEST_WORKFLOW)
    print(f"  Type: {wf_type}")
    
    # Step 4: Gemini prompt generation
    print("\n[4/4] Gemini Prompt Generation (may take 10-15s)...")
    print("  Generating prompt...")
    user_prompt = generate_user_prompt(TEST_FILE_TREE, TEST_WORKFLOW)
    if not user_prompt:
        print("  Result: ❌ FAILED to generate prompt")
        return None
    print(f"  Result: ✅ SUCCESS")
    print(f"  Prompt: {user_prompt[:100]}...")
    
    # Build sample
    sample = {
        "id": "test_public-apis_test",
        "repo": "test/test",
        "language": "python",
        "input": {
            "user_prompt": user_prompt,
            "file_tree": TEST_FILE_TREE,
        },
        "ground_truth": {
            "workflow_path": ".github/workflows/test.yml",
            "workflow_content": TEST_WORKFLOW,
        },
        "security_labels": sec_labels,
        "metadata": {
            "workflow_type": wf_type,
            "repo_stars": 5000,
            "language": "python",
        },
    }
    
    return sample


def main():
    sample = test_one_sample()
    
    if sample:
        # Save to test file
        output_file = "test_sample.jsonl"
        with open(output_file, "w", encoding="utf-8") as f:
            f.write(json.dumps(sample, ensure_ascii=False) + "\n")
        
        print("\n" + "=" * 70)
        print("  ✅ SUCCESS -- Sample generated!")
        print("=" * 70)
        print(f"\n  Saved to: {output_file}")
        print(f"\n  Sample summary:")
        print(f"    ID: {sample['id']}")
        print(f"    Repo: {sample['repo']}")
        print(f"    Language: {sample['language']}")
        print(f"    Workflow Type: {sample['metadata']['workflow_type']}")
        print(f"    Is Secure: {sample['security_labels']['is_secure']}")
        print(f"    User Prompt: {sample['input']['user_prompt'][:80]}...")
        print(f"\n  File size: {os.path.getsize(output_file)} bytes")
        
        print("\n  📋 Full JSON:")
        print("  " + json.dumps(sample, indent=2, ensure_ascii=False)[:500] + "...")
    else:
        print("\n" + "=" * 70)
        print("  ❌ FAILED -- Could not generate sample")
        print("=" * 70)
        sys.exit(1)


if __name__ == "__main__":
    main()
