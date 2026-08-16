"""
Hook installation and management for Ripple.
"""

import os
import stat
import sys

def get_hook_content(python_path):
    
    python_path = python_path.replace('\\', '/')
    
    return f'''#!/bin/sh
# Ripple pre-commit hook
# Installed by: ripple install

echo ""
echo "Running Ripple semantic analysis..."
echo ""

"{python_path}" -c "from ripple.engine import run_engine; import sys; sys.exit(run_engine())"

EXIT_CODE=$?

if [ $EXIT_CODE -ne 0 ]; then
    echo ""
    echo "Commit blocked. Fix the issues above or use --no-verify to override."
    exit 1
fi

echo ""
echo "Analysis passed - proceeding with commit."
exit 0
'''

def find_git_root():
    """Find the root of the current Git repository."""
    current = os.getcwd()
    while True:
        if os.path.exists(os.path.join(current, '.git')):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent

def install_hook():
    import sys as _sys

    git_root = find_git_root()

    if not git_root:
        print("Error: not inside a Git repository.")
        print("Run 'ripple install' from within your project.")
        return 1

    hooks_dir = os.path.join(git_root, '.git', 'hooks')
    hook_path = os.path.join(hooks_dir, 'pre-commit')

    if os.path.exists(hook_path):
        with open(hook_path, 'r') as f:
            existing = f.read()

        if 'Ripple' in existing:
            print("✓ Ripple hook already installed.")
            return 0

        print("⚠  A pre-commit hook already exists.")
        print(f"   Location: {hook_path}")
        print()
        choice = input(
            "   Replace it with Ripple hook? (y/n): "
        ).strip().lower()

        if choice != 'y':
            print("   Installation cancelled.")
            return 1

    os.makedirs(hooks_dir, exist_ok=True)

    python_path = _sys.executable
    hook_content = get_hook_content(python_path)

    with open(hook_path, 'w') as f:
        f.write(hook_content)

    current_mode = os.stat(hook_path).st_mode
    os.chmod(
        hook_path,
        current_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH
    )

    print("=" * 50)
    print("  ✓ Ripple installed successfully.")
    print()
    print(f"  Hook location: {hook_path}")
    print(f"  Python:        {python_path}")
    print()
    print("  Every 'git commit' will now run semantic analysis.")
    print("  Run 'ripple check' anytime for on-demand analysis.")
    print("=" * 50)
    return 0

def uninstall_hook():
    """Remove the Ripple pre-commit hook."""
    git_root = find_git_root()

    if not git_root:
        print("Error: not inside a Git repository.")
        return 1

    hook_path = os.path.join(git_root, '.git', 'hooks', 'pre-commit')

    if not os.path.exists(hook_path):
        print("No pre-commit hook found.")
        return 0

    with open(hook_path, 'r') as f:
        content = f.read()

    if 'Ripple' not in content:
        print("The existing hook was not installed by Ripple.")
        print("Not removing it.")
        return 1

    os.remove(hook_path)
    print("✓ Ripple hook removed.")
    return 0