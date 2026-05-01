#!/usr/bin/env python3
"""
Evaluate entire GitHub Actions dataset with zizmor, actionlint, and yamllint
Exports results to CSV for analysis
"""

import json
import subprocess
import sys
import tempfile
import os
from pathlib import Path
from collections import Counter
import csv

def run_tool(filepath, tool_name):
    """Run a tool on a YAML file and return structured results"""
    try:
        if tool_name == "zizmor":
            result = subprocess.run(
                ["zizmor", filepath],
                capture_output=True,
                timeout=30,
                text=True
            )
            output = result.stdout + result.stderr
            
            # Count findings from zizmor output
            high_count = output.count("error[")
            medium_count = output.count("warning[")
            total_findings = high_count + medium_count
            
            return {
                "status": "pass" if total_findings == 0 else "fail",
                "findings": total_findings,
                "high_severity": high_count,
                "medium_severity": medium_count,
                "exit_code": result.returncode
            }
        
        elif tool_name == "actionlint":
            result = subprocess.run(
                ["actionlint", filepath],
                capture_output=True,
                timeout=30,
                text=True
            )
            output = result.stdout + result.stderr
            errors = len([line for line in output.split('\n') if line.strip() and ':' in line])
            
            return {
                "status": "pass" if result.returncode == 0 else "fail",
                "errors": errors,
                "exit_code": result.returncode
            }
        
        elif tool_name == "yamllint":
            result = subprocess.run(
                ["yamllint", filepath],
                capture_output=True,
                timeout=30,
                text=True
            )
            output = result.stdout + result.stderr
            error_count = len([line for line in output.split('\n') if 'error' in line.lower()])
            warning_count = len([line for line in output.split('\n') if 'warning' in line.lower()])
            
            return {
                "status": "pass" if result.returncode == 0 else "fail",
                "errors": error_count,
                "warnings": warning_count,
                "exit_code": result.returncode
            }
    
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "error": "timeout"}
    except FileNotFoundError:
        return {"status": "not_installed", "error": f"{tool_name} not found"}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def evaluate_workflow(sample, temp_dir):
    """Evaluate a single workflow with all 3 tools"""
    sample_id = sample.get("id", "unknown")
    repo = sample.get("repo", "unknown")
    language = sample.get("language", "unknown")
    workflow_type = sample.get("metadata", {}).get("workflow_type", "unknown")
    
    # Extract workflow YAML
    workflow_content = sample.get("ground_truth", {}).get("workflow_content")
    if not workflow_content:
        return {
            "id": sample_id,
            "repo": repo,
            "language": language,
            "workflow_type": workflow_type,
            "status": "skip",
            "error": "no_workflow_content"
        }
    
    # Save to temp file
    temp_file = os.path.join(temp_dir, f"{sample_id}.yml")
    try:
        with open(temp_file, 'w', encoding='utf-8') as f:
            f.write(workflow_content)
    except Exception as e:
        return {
            "id": sample_id,
            "repo": repo,
            "language": language,
            "workflow_type": workflow_type,
            "status": "error",
            "error": f"write_failed: {e}"
        }
    
    # Run tools
    zizmor_result = run_tool(temp_file, "zizmor")
    actionlint_result = run_tool(temp_file, "actionlint")
    yamllint_result = run_tool(temp_file, "yamllint")
    
    # Clean up
    try:
        os.remove(temp_file)
    except:
        pass
    
    # Combine results
    return {
        "id": sample_id,
        "repo": repo,
        "language": language,
        "workflow_type": workflow_type,
        "zizmor_status": zizmor_result.get("status"),
        "zizmor_findings": zizmor_result.get("findings", 0),
        "zizmor_high_severity": zizmor_result.get("high_severity", 0),
        "zizmor_medium_severity": zizmor_result.get("medium_severity", 0),
        "actionlint_status": actionlint_result.get("status"),
        "actionlint_errors": actionlint_result.get("errors", 0),
        "yamllint_status": yamllint_result.get("status"),
        "yamllint_errors": yamllint_result.get("errors", 0),
        "yamllint_warnings": yamllint_result.get("warnings", 0),
        "overall_status": "pass" if (zizmor_result.get("findings", 0) == 0 and 
                                      actionlint_result.get("errors", 0) == 0) else "fail"
    }


def main():
    dataset_file = "github_actions_dataset.jsonl"
    output_file = "dataset_evaluation_results.csv"
    
    if not os.path.exists(dataset_file):
        print(f"Error: {dataset_file} not found")
        sys.exit(1)
    
    print(f"Loading dataset from {dataset_file}...")
    
    # Load dataset
    samples = []
    try:
        with open(dataset_file, 'r', encoding='utf-8') as f:
            for i, line in enumerate(f):
                try:
                    samples.append(json.loads(line.strip()))
                except json.JSONDecodeError:
                    print(f"  Warning: skipping line {i+1} (invalid JSON)")
    except Exception as e:
        print(f"Error reading dataset: {e}")
        sys.exit(1)
    
    print(f"Loaded {len(samples)} workflows")
    print(f"Evaluating with zizmor, actionlint, yamllint...")
    print()
    
    # Create temp directory for workflow files
    temp_dir = tempfile.mkdtemp()
    
    # Evaluate all workflows
    results = []
    for i, sample in enumerate(samples, 1):
        result = evaluate_workflow(sample, temp_dir)
        results.append(result)
        
        # Print progress
        if i % 10 == 0 or i == len(samples):
            print(f"  [{i}/{len(samples)}] Evaluated {sample.get('id', 'unknown')[:40]}")
    
    # Cleanup temp directory
    try:
        import shutil
        shutil.rmtree(temp_dir)
    except:
        pass
    
    # Write results to CSV
    print(f"\nWriting results to {output_file}...")
    
    fieldnames = [
        "id", "repo", "language", "workflow_type",
        "zizmor_status", "zizmor_findings", "zizmor_high_severity", "zizmor_medium_severity",
        "actionlint_status", "actionlint_errors",
        "yamllint_status", "yamllint_errors", "yamllint_warnings",
        "overall_status"
    ]
    
    try:
        with open(output_file, 'w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(results)
    except Exception as e:
        print(f"Error writing CSV: {e}")
        sys.exit(1)
    
    # Print summary statistics
    print("\n" + "="*70)
    print("EVALUATION SUMMARY")
    print("="*70)
    
    total = len(results)
    zizmor_pass = len([r for r in results if r.get("zizmor_findings", 0) == 0])
    actionlint_pass = len([r for r in results if r.get("actionlint_errors", 0) == 0])
    yamllint_pass = len([r for r in results if r.get("yamllint_errors", 0) == 0])
    overall_pass = len([r for r in results if r.get("overall_status") == "pass"])
    
    print(f"Total workflows evaluated: {total}")
    print(f"Zizmor pass rate: {zizmor_pass}/{total} ({100*zizmor_pass/total:.1f}%)")
    print(f"Actionlint pass rate: {actionlint_pass}/{total} ({100*actionlint_pass/total:.1f}%)")
    print(f"Yamllint pass rate: {yamllint_pass}/{total} ({100*yamllint_pass/total:.1f}%)")
    print(f"Overall pass rate: {overall_pass}/{total} ({100*overall_pass/total:.1f}%)")
    
    print(f"\nZizmor findings distribution:")
    findings_counts = Counter(r.get("zizmor_findings", 0) for r in results)
    for count in sorted(findings_counts.keys())[:10]:
        print(f"  {count} findings: {findings_counts[count]} workflows")
    
    print(f"\nLanguage distribution:")
    lang_counts = Counter(r.get("language") for r in results)
    for lang, count in lang_counts.most_common():
        print(f"  {lang}: {count}")
    
    print(f"\nWorkflow type distribution:")
    type_counts = Counter(r.get("workflow_type") for r in results)
    for wf_type, count in type_counts.most_common():
        print(f"  {wf_type}: {count}")
    
    print(f"\n✅ Results saved to: {output_file}")
    print("="*70)


if __name__ == "__main__":
    main()
