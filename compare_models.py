#!/usr/bin/env python3
"""
Compare Mistral Full-Precision vs Quantized for GitHub Actions generation
Generates workflows, evaluates with zizmor/actionlint/yamllint, and compares results
"""

import json
import subprocess
import sys
import tempfile
import os
import csv
import time
from pathlib import Path
import urllib.request
import urllib.error

# Ollama API endpoint
OLLAMA_API = "http://localhost:11434/api/generate"

PROMPT_TEMPLATE = """Generate a GitHub Actions workflow YAML for the following scenario:

File tree:
{file_tree}

Requirements:
- Create a workflow that fits this repository
- Use modern GitHub Actions
- Include proper error handling
- Use pinned action versions (commit SHA, not tags)
- Set minimal permissions
- NO hardcoded secrets

Output ONLY the YAML workflow, nothing else. Start with 'name:' and end at the last line of YAML."""


def generate_workflow_ollama(model_name, file_tree, max_retries=3):
    """Generate workflow using Ollama HTTP API"""
    prompt = PROMPT_TEMPLATE.format(file_tree=file_tree)
    
    for attempt in range(max_retries):
        try:
            # Prepare request payload
            payload = {
                "model": model_name,
                "prompt": prompt,
                "stream": False,
                "temperature": 0.7
            }
            
            # Make HTTP request to Ollama API
            req = urllib.request.Request(
                OLLAMA_API,
                data=json.dumps(payload).encode('utf-8'),
                headers={'Content-Type': 'application/json'}
            )
            
            with urllib.request.urlopen(req, timeout=180) as response:
                response_data = json.loads(response.read().decode('utf-8'))
                output = response_data.get('response', '').strip()
                
                if output:
                    # Clean up output - extract YAML portion
                    if "yaml" in output.lower():
                        output = output.split("```yaml")[-1]
                    if "```" in output:
                        output = output.split("```")[0]
                    return output.strip()
                else:
                    print(f"    [⚠️ Attempt {attempt+1}] Empty response from {model_name}")
                    time.sleep(2)
                    
        except urllib.error.URLError as e:
            print(f"    [⚠️ Attempt {attempt+1}] {model_name} error: {str(e)[:100]}")
            time.sleep(2)
        except subprocess.TimeoutExpired:
            print(f"    [⚠️ Timeout on {model_name}]")
            time.sleep(2)
        except Exception as e:
            print(f"    [❌ Error with {model_name}]: {e}")
            time.sleep(2)
    
    return None


def run_zizmor(filepath):
    """Run zizmor and return findings count"""
    try:
        result = subprocess.run(
            ["zizmor", filepath],
            capture_output=True,
            timeout=30,
            text=True,
            encoding='utf-8',
            errors='replace'
        )
        output = result.stdout + result.stderr
        high_count = output.count("error[")
        medium_count = output.count("warning[")
        return high_count, medium_count
    except:
        return None, None


def run_actionlint(filepath):
    """Run actionlint and return error count"""
    try:
        result = subprocess.run(
            ["actionlint", filepath],
            capture_output=True,
            timeout=30,
            text=True,
            encoding='utf-8',
            errors='replace'
        )
        output = result.stdout + result.stderr
        errors = len([line for line in output.split('\n') if line.strip() and ':' in line and ('error' in line.lower() or 'syntax-check' in line)])
        return errors
    except:
        return None


def run_yamllint(filepath):
    """Run yamllint and return error count"""
    try:
        result = subprocess.run(
            ["yamllint", filepath],
            capture_output=True,
            timeout=30,
            text=True,
            encoding='utf-8',
            errors='replace'
        )
        output = result.stdout + result.stderr
        errors = len([line for line in output.split('\n') if 'error' in line.lower()])
        return errors
    except:
        return None


def evaluate_generated_workflow(model_name, workflow_yaml):
    """Evaluate a generated workflow"""
    if not workflow_yaml:
        return {
            "status": "generation_failed",
            "zizmor_high": None,
            "zizmor_medium": None,
            "actionlint_errors": None,
            "yamllint_errors": None
        }
    
    # Save to temp file
    temp_file = tempfile.NamedTemporaryFile(mode='w', suffix='.yml', delete=False, encoding='utf-8')
    try:
        temp_file.write(workflow_yaml)
        temp_file.close()
        
        # Run evaluations
        zizmor_high, zizmor_medium = run_zizmor(temp_file.name)
        actionlint_errors = run_actionlint(temp_file.name)
        yamllint_errors = run_yamllint(temp_file.name)
        
        return {
            "status": "success",
            "zizmor_high": zizmor_high if zizmor_high is not None else 0,
            "zizmor_medium": zizmor_medium if zizmor_medium is not None else 0,
            "actionlint_errors": actionlint_errors if actionlint_errors is not None else 0,
            "yamllint_errors": yamllint_errors if yamllint_errors is not None else 0
        }
    finally:
        os.unlink(temp_file.name)


def main():
    dataset_file = "github_actions_dataset.jsonl"
    output_file = "model_comparison_results.csv"
    
    # Check if Ollama is running
    try:
        req = urllib.request.Request(f"{OLLAMA_API.replace('/api/generate', '')}/api/tags", headers={})
        with urllib.request.urlopen(req, timeout=5) as response:
            response.read()
    except:
        print("❌ Ollama is not running. Start it with: ollama serve")
        sys.exit(1)
    
    # Load dataset
    print(f"Loading dataset from {dataset_file}...")
    samples = []
    try:
        with open(dataset_file, 'r', encoding='utf-8') as f:
            for line in f:
                if line.strip():
                    samples.append(json.loads(line.strip()))
    except Exception as e:
        print(f"Error loading dataset: {e}")
        sys.exit(1)
    
    print(f"✅ Loaded {len(samples)} workflows\n")
    
    # Limit to first 2 for quick test
    samples = samples[:2]
    print(f"🧪 Running comparison on {len(samples)} samples\n")
    
    model1 = "mistral:latest"
    model2 = "mistral:7b-instruct-q4_K_M"
    
    results = []
    
    print("=" * 80)
    print(f"Comparing {model1} vs {model2}")
    print("=" * 80)
    print()
    
    for i, sample in enumerate(samples, 1):
        sample_id = sample.get("id", f"sample_{i}")[:40]
        file_tree = sample.get("input", {}).get("file_tree", "")[:500]  # Limit context
        
        print(f"[{i}/{len(samples)}] {sample_id}")
        
        # Generate with model 1
        print(f"  🔹 Generating with {model1}...", end="", flush=True)
        yaml1 = generate_workflow_ollama(model1, file_tree)
        print(" ✓" if yaml1 else " ✗")
        
        # Generate with model 2
        print(f"  🔸 Generating with {model2}...", end="", flush=True)
        yaml2 = generate_workflow_ollama(model2, file_tree)
        print(" ✓" if yaml2 else " ✗")
        
        # Evaluate both
        print(f"  📊 Evaluating...", end="", flush=True)
        eval1 = evaluate_generated_workflow(model1, yaml1)
        eval2 = evaluate_generated_workflow(model2, yaml2)
        print(" ✓")
        
        # Store results
        results.append({
            "sample_id": sample_id,
            "repo": sample.get("repo", ""),
            "language": sample.get("language", ""),
            "workflow_type": sample.get("metadata", {}).get("workflow_type", ""),
            
            # Model 1 results
            f"{model1}_status": eval1["status"],
            f"{model1}_zizmor_high": eval1["zizmor_high"],
            f"{model1}_zizmor_medium": eval1["zizmor_medium"],
            f"{model1}_actionlint": eval1["actionlint_errors"],
            f"{model1}_yamllint": eval1["yamllint_errors"],
            f"{model1}_yaml": yaml1 if yaml1 else "",
            
            # Model 2 results
            f"{model2}_status": eval2["status"],
            f"{model2}_zizmor_high": eval2["zizmor_high"],
            f"{model2}_zizmor_medium": eval2["zizmor_medium"],
            f"{model2}_actionlint": eval2["actionlint_errors"],
            f"{model2}_yamllint": eval2["yamllint_errors"],
            f"{model2}_yaml": yaml2 if yaml2 else "",
            
            # Comparison
            "zizmor_high_diff": (eval2.get("zizmor_high", 0) or 0) - (eval1.get("zizmor_high", 0) or 0),
            "actionlint_diff": (eval2.get("actionlint_errors", 0) or 0) - (eval1.get("actionlint_errors", 0) or 0),
        })
        print()
    
    # Write results
    print("\n" + "=" * 80)
    print("Writing results to CSV...")
    print("=" * 80)
    
    fieldnames = list(results[0].keys()) if results else []
    
    try:
        with open(output_file, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(results)
        print(f"✅ Results saved to: {output_file}\n")
    except Exception as e:
        print(f"Error writing CSV: {e}")
        sys.exit(1)
    
    # Print summary
    print("=" * 80)
    print("COMPARISON SUMMARY")
    print("=" * 80)
    
    success1 = len([r for r in results if r.get(f"{model1}_status") == "success"])
    success2 = len([r for r in results if r.get(f"{model2}_status") == "success"])
    
    print(f"\nGeneration Success Rate:")
    print(f"  {model1}: {success1}/{len(results)}")
    print(f"  {model2}: {success2}/{len(results)}")
    
    if success1 > 0 or success2 > 0:
        avg_zizmor_1 = sum(r.get(f"{model1}_zizmor_high") or 0 for r in results) / len(results)
        avg_zizmor_2 = sum(r.get(f"{model2}_zizmor_high") or 0 for r in results) / len(results)
        
        print(f"\nAverage Zizmor High Severity Issues:")
        print(f"  {model1}: {avg_zizmor_1:.2f}")
        print(f"  {model2}: {avg_zizmor_2:.2f}")
        print(f"  Difference: {avg_zizmor_2 - avg_zizmor_1:+.2f}")
        
        avg_actionlint_1 = sum(r.get(f"{model1}_actionlint") or 0 for r in results) / len(results)
        avg_actionlint_2 = sum(r.get(f"{model2}_actionlint") or 0 for r in results) / len(results)
        
        print(f"\nAverage Actionlint Errors:")
        print(f"  {model1}: {avg_actionlint_1:.2f}")
        print(f"  {model2}: {avg_actionlint_2:.2f}")
        print(f"  Difference: {avg_actionlint_2 - avg_actionlint_1:+.2f}")
    
    print("\n" + "=" * 80)
    print("✅ Comparison complete!")
    print("=" * 80)


if __name__ == "__main__":
    main()
