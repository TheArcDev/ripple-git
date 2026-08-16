#!/usr/bin/env python3

import sys
import os
import argparse
import subprocess
import git
import networkx as nx

from ripple.engine import (
    get_all_python_files,
    get_changed_files,
    extract_functions,
    get_semantic_changes,
    build_full_graph,
    build_staged_graph,
    get_blast_radius,
    check_call_sites,
    generate_commit_message
)

try:
    from colorama import init, Fore, Style
    init(autoreset=True)
    HAS_COLOR =True
except ImportError:
    HAS_COLOR = False

def red(text):
    return Fore.RED + Style.BRIGHT + text + Style.RESET_ALL if HAS_COLOR else text

def yellow(text):
    return Fore.YELLOW + Style.BRIGHT + text + Style.RESET_ALL if HAS_COLOR else text

def green(text):
    return Fore.GREEN + Style.BRIGHT + text + Style.RESET_ALL if HAS_COLOR else text

def cyan(text):
    return Fore.CYAN + Style.BRIGHT + text + Style.RESET_ALL if HAS_COLOR else text


def get_working_tree_changes(repo):

    changed = {}
    repo_path = repo.working_dir

    excluded_files = {
        'engine.py', 'ripple.py', 'parse_ast.py',
        'read_diff.py', 'read_commit.py',
        'semantic_diff.py', 'dependency_graph.py',
        'debug.py'
    }

    modified = repo.git.diff('HEAD', '--name-only').strip()
    new_files = repo.git.diff('--name-only', '--diff-filter=A').strip()

    all_modified = set()
    if modified:
        all_modified.update(modified.split('\n'))
    if new_files:
        all_modified.update(new_files.split('\n'))

    for filepath in all_modified:
        filepath = filepath.strip()
        if not filepath:
            continue
        filepath = filepath.replace('\\', '/')
        if not filepath.endswith('.py'):
            continue
            
        if os.path.basename(filepath) in excluded_files:
            continue

        try:
            old_content = (
                repo.head.commit.tree / filepath
            ).data_stream.read().decode('utf-8')
        except (KeyError, AttributeError, UnicodeDecodeError, ValueError):
            old_content = None

        full_path = os.path.join(repo_path, filepath)

        try:
            with open(full_path, 'r', encoding='utf-8') as f:
                new_content = f.read()

        except (IOError, OSError, UnicodeDecodeError):
            new_content = None

        if old_content is not None or new_content is not None:
            changed[filepath] = {
                'old': old_content,
                'new': new_content
            }

    return changed

def run_check(mode="auto"):

    try:
        repo = git.Repo('.')
    except git.InvalidGitRepositoryError:
        print(red("Error: Not a Git repository"))
        return 1

    print("=" * 55)
    print(cyan("    RIPPLE — SEMANTIC CHECK"))
    print("=" * 55)

    staged_raw  = repo.git.diff('--name-only', '--cached').strip()
    has_staged  = bool(staged_raw)

    working_raw = repo.git.diff('HEAD', '--name-only').strip()
    has_working = bool(working_raw)

    if mode == "auto":
        if has_staged:
            use_staged = True
            print(f"\n  Mode: Staged changes")
            print(f"  Analyzing {len(staged_raw.split(chr(10)))} staged file(s)...")

        elif has_working:
            use_staged = False
            print(f"\n  Mode: Working tree (no staged changes found)")
            print(f"  Analyzing {len(working_raw.split(chr(10)))} modified file(s)...")

        else:
            print(green("\n  Working tree is clean. Nothing to analyze."))
            print("=" * 55)
            return 0

    elif mode == "staged":
        if not has_staged:
            status_output    = repo.git.status('--short').strip()
            has_staged_files = any(
                line.startswith(('A ', 'M ', 'D ', 'R '))
                for line in status_output.split('\n')
                if line
            )
            if has_staged_files:
                print(yellow("\n  Mode: Staged"))
                print("  Staged files are identical to HEAD.")
                print("  No changes to analyze.")
            else:
                print(yellow("\n  Mode: Staged"))
                print("  Nothing is staged.")
                print("  Run 'git add <file>' first.")
            print("=" * 55)
            return 0

        use_staged = True
        print(f"\n  Mode: Staged changes only")

    elif mode == "all":
        has_any = bool(repo.git.diff('HEAD', '--name-only').strip())
        if not has_any:
            print(green("\n  Working tree is clean. Nothing to analyze."))
            print("=" * 55)
            return 0
        use_staged = False
        print(f"\n  Analyzing working tree changes...")

    # Safety default
    if 'use_staged' not in locals():
        use_staged = True

    if use_staged:
        changed_files = get_changed_files(repo)
    else:
        changed_files = get_working_tree_changes(repo)

    if not changed_files:
        print(green("\n  No Python files changed."))
        print("=" * 55)
        return 0

    semantic_changes = get_semantic_changes(changed_files)

    if not semantic_changes:
        print(green("\n  No semantic changes detected."))
        print("  (Comments and whitespace changes don't affect behavior)")
        print("=" * 55)
        return 0

    all_files = get_all_python_files(repo)

    try:
        G_head, funcs_head = build_full_graph(repo, all_files)
    except ValueError:
        G_head     = nx.DiGraph()
        funcs_head = {}

    G_staged     = nx.DiGraph()
    funcs_staged = {}

    has_additions = any(
        any(v.get('status') == 'ADDED' for v in changes.values())
        for changes in semantic_changes.values()
        if '__SYNTAX_ERROR__' not in changes
    )

    if has_additions:
        G_staged, funcs_staged = build_staged_graph(repo, all_files)

    call_issues      = check_call_sites(semantic_changes, all_files)
    highest_severity = "INFO"

    for filepath, changes in semantic_changes.items():
        print(f"\n{cyan('File: ' + filepath)}")
        print("-" * 40)

        if '__SYNTAX_ERROR__' in changes:
            error   = changes['__SYNTAX_ERROR__']
            line    = error.get('line',    'unknown')
            message = error.get('message', 'could not parse file')
            print(f"\n  [{red('⛔ CRITICAL')}] Syntax error — file cannot be parsed")
            print(f"    Line {line}: {message}")
            print(f"    Fix the syntax error before committing.")
            highest_severity = "CRITICAL"
            continue

        for func_name, change_data in changes.items():
            status = change_data['status']

            if status == 'ADDED':
                blast = get_blast_radius(G_staged, funcs_staged, func_name)
            else:
                blast = get_blast_radius(G_head, funcs_head, func_name)

            func_call_issues = call_issues.get(func_name, [])
            has_critical     = any(
                i['severity'] == 'CRITICAL' for i in func_call_issues
            )

            if has_critical:
                severity = "CRITICAL"
            elif len(blast) >= 1:
                severity = "WARN"
            else:
                severity = "INFO"

            if severity == "CRITICAL":
                highest_severity = "CRITICAL"
            elif severity == "WARN" and highest_severity != "CRITICAL":
                highest_severity = "WARN"

            if severity == "CRITICAL":
                icon = red("⛔ CRITICAL")
            elif severity == "WARN":
                icon = yellow("⚠  WARN   ")
            else:
                icon = green("✓  INFO   ")

            detail  = (
                change_data.get('detail') or
                change_data.get('old_detail') or
                {}
            )
            display = detail.get('display_name', func_name)

            print(f"\n  [{icon}] [{status}] {display}()")

            if status == 'MODIFIED':
                for c in change_data['changes']:
                    print(f"    → {c}")

            elif status == 'ADDED':
                params = change_data['detail'].get('params', [])
                print(f"    → Parameters: {params}")

            elif status == 'DELETED':
                params = change_data['detail'].get('params', [])
                print(f"    → Had Parameters: {params}")

            if func_call_issues:
                print(f"\n    {red('Real breakage detected:')}")
                for issue in func_call_issues:
                    print(f"    {issue['message']}")
                    for site in issue['sites']:
                        alias_note = (
                            f" via alias '{site['via_alias']}'"
                            if site.get('via_alias')
                            else ""
                        )
                        print(
                            f"      → {site['file']} "
                            f"line {site['line']} "
                            f"({site['args_display']} passed{alias_note})"
                        )

            elif blast:
                print(f"\n    Blast radius — {len(blast)} function(s) affected:")
                for affected in blast:
                    print(
                        f"      - {affected['display_name']}() "
                        f"in {affected['file']}"
                    )

            else:
                print(f"    No other functions depend on this.")

    print("\n" + "=" * 55)

    if highest_severity == "CRITICAL":
        print(red("⛔  CRITICAL ISSUES FOUND"))
        print(red("    These will break your codebase if committed."))
        print(red("    Fix before running 'git commit'."))

    elif highest_severity == "WARN":
        print(yellow("⚠   WARNINGS FOUND"))
        print(yellow("    Other functions depend on these changes."))
        print(yellow("    Review the blast radius above before committing."))

    else:
        print(green("✓   All clean — safe to commit."))

    print("=" * 55)
    return 0

def run_commit():

    try:
        repo = git.Repo('.')
    except git.InvalidGitRepositoryError:
        print(red("  Error: Not a Git repository"))
        return 1

    print("=" * 55)
    print(cyan("    RIPPLE — SMART COMMIT"))
    print("=" * 55)

    staged_raw = repo.git.diff('--name-only', '--cached').strip()
    if not staged_raw:
        print(yellow("\n  Nothing staged. Run 'git add' first."))
        print("=" * 55)
        return 1

    print(f"\n  Analyzing staged changes...")

    changed_files    = get_changed_files(repo)
    semantic_changes = get_semantic_changes(changed_files)
    all_files        = get_all_python_files(repo)

    try:
        G_head, funcs_head = build_full_graph(repo, all_files)
    except ValueError:
        G_head     = nx.DiGraph()
        funcs_head = {}

    G_staged     = nx.DiGraph()
    funcs_staged = {}

    has_additions = any(
        any(v.get('status') == 'ADDED' for v in changes.values())
        for changes in semantic_changes.values()
        if '__SYNTAX_ERROR__' not in changes
    )

    if has_additions:
        G_staged, funcs_staged = build_staged_graph(repo, all_files)

    call_issues = check_call_sites(semantic_changes, all_files)

    has_critical = False
    for func_issues in call_issues.values():
        if any(i['severity'] == 'CRITICAL' for i in func_issues):
            has_critical = True
            break

    for changes in semantic_changes.values():
        if '__SYNTAX_ERROR__' in changes:
            has_critical = True
            break

    if has_critical:
        print(red("\n  ⛔ CRITICAL ISSUES FOUND — cannot commit."))
        print(red("  Run 'python ripple.py check --staged' to see details."))
        print(red("  Fix issues before committing."))
        print("=" * 55)
        return 1

    print(green("  ✓ Analysis passed — no critical issues.\n"))

    if semantic_changes:
        suggested = generate_commit_message(
            semantic_changes, call_issues,
            G_head, funcs_head,
            G_staged, funcs_staged
        )
    else:
        suggested = None

    if suggested:
        print(cyan("  Suggested commit message:"))
        print("  " + "-" * 40)
        for line in suggested.split('\n'):
            print(f"  {line}")
        print("  " + "-" * 40)
    else:
        print("  No semantic changes detected.")
        print("  Standard commit message recommended.")

    # Show options
    print()
    print("  What would you like to do?")
    print(cyan("  ──────────────────────────────────────"))
    if suggested:
        print("  [U] Use suggested message")
    print("  [W] Write your own message")
    print("  [Q] Quit — don't commit  (or Ctrl+C)")
    print(cyan("  ──────────────────────────────────────"))

    prompt      = "  Enter U, W, or Q: " if suggested else "  Enter W or Q: "
    attempts    = 0
    max_attempts = 5

    while True:
        try:
            choice = input(prompt).strip().upper()
        except (KeyboardInterrupt, EOFError):
            print(yellow("\n  Cancelled."))
            return 1

        if choice == 'Q':
            print(yellow("\n  Commit cancelled."))
            return 0

        elif choice == 'U' and suggested:
            message = suggested
            break

        elif choice == 'W':
            try:
                message = input("\n  Enter your commit message: ").strip()
                if not message:
                    print(yellow("  Message cannot be empty. Try again."))
                    continue
                break
            except (KeyboardInterrupt, EOFError):
                print(yellow("\n  Cancelled."))
                return 1

        elif choice == 'U' and not suggested:
            print(yellow("  No suggested message available. Write your own."))
            attempts += 1

        else:
            attempts += 1
            print(f"  Please enter {'U, ' if suggested else ''}W, or Q.")

        if attempts >= max_attempts:
            print(yellow("\n  Too many invalid attempts. Commit cancelled."))
            return 1

    try:
        result = subprocess.run(
            ['git', 'commit', '--no-verify', '-m', message],
            capture_output=True,
            text=True,
            encoding='utf-8'
        )

        if result.returncode == 0:
            print(green("\n  ✓ Committed successfully."))
            print(f"\n  {result.stdout.strip()}")
        else:
            print(red("\n  ✗ Commit failed:"))
            print(f"  {result.stderr.strip()}")
            return 1

    except Exception as e:
        print(red(f"\n  Error running commit: {e}"))
        return 1

    print("=" * 55)
    return 0

def main():
    parser = argparse.ArgumentParser(
        prog='ripple',
        description='Ripple - Semantic commit analysis for Python'
    )

    subparsers = parser.add_subparsers(dest='command')

    check_parser = subparsers.add_parser(
        'check',
        help='Analyze current changes without committing'
    )

    check_parser.add_argument(
        '--staged',
        action='store_true',
        help='Only analyze staged changes'
    )

    check_parser.add_argument(
        '--working',
        action='store_true',
        help='Analyze working tree changes including unstaged'
    )

    commit_parser = subparsers.add_parser(
        'commit',
        help='Analyze changes, suggest a commit message, and commit'
    )

    install_parser = subparsers.add_parser(
        'install',
        help='Install Ripple hook into current Git repository'
    )

    uninstall_parser = subparsers.add_parser(
    'uninstall',
    help='Remove Ripple hook from current Git repository'
    )

    args = parser.parse_args()

    if args.command == 'check':
        if args.staged:
            mode = "staged"
        elif getattr(args, 'working', False):
            mode = "all"
        else:
            mode = "auto"

        sys.exit(run_check(mode))

    elif args.command == 'commit':
        sys.exit(run_commit())

    elif args.command == 'install':
        from ripple.hook import install_hook
        sys.exit(install_hook())

    elif args.command == 'uninstall':
        from ripple.hook import uninstall_hook
        sys.exit(uninstall_hook())

    else:
        parser.print_help()
        sys.exit(0)

if __name__ == '__main__':
    main()
    


    

    
