import ast
import git
import networkx as nx
import subprocess
import os
from colorama import init, Fore, Style
init(autoreset=True)

def get_changed_files(repo):
    changed = {}
    staged = repo.git.diff('--name-only', '--cached').strip()

    new_files = repo.git.diff(
        '--name-only', '--cached', '--diff-filter=A'
    ).strip()

    all_staged = set()

    if staged:
        all_staged.update(staged.split('\n'))
    if new_files:
        all_staged.update(new_files.split('\n'))

    if all_staged:
        for filepath in all_staged:
            filepath = filepath.strip()
            if not filepath:
                continue

            filepath = filepath.replace('\\', '/')
            if not filepath.endswith('.py'):
                continue

            try:
                old_content = (
                    repo.head.commit.tree / filepath
                ).data_stream.read().decode('utf-8')
            except (KeyError, AttributeError, UnicodeDecodeError, ValueError):
                old_content = None

            result = subprocess.run(
                ['git', 'show', f':{filepath}'],
                capture_output=True,
                text=True,
                encoding='utf-8'
            )
            new_content = result.stdout if result.returncode == 0 else None

            if old_content is not None or new_content is not None:
                changed[filepath] = {
                    'old': old_content,
                    'new': new_content
                }

    else:
        try:
            commit_new = repo.head.commit
        except ValueError:
            return {}

        if len(commit_new.parents) == 0:
            return {}

        elif len(commit_new.parents) == 1:
            commit_old = commit_new.parents[0]

        else:
            commit_old = commit_new.parents[0]
            print("  Note: Merge commit detected — analyzing changes from first parent only")

        if 'commit_old' not in locals():
            return {}

        for diff in commit_old.diff(commit_new):
            if diff.b_path and diff.b_path.endswith('.py'):
                try:
                    old_content = (
                        diff.a_blob.data_stream.read().decode('utf-8')
                        if diff.a_blob else None
                    )
                    new_content = (
                        diff.b_blob.data_stream.read().decode('utf-8')
                        if diff.b_blob else None
                    )
                    changed[diff.b_path] = {
                        'old': old_content,
                        'new': new_content
                    }
                except (AttributeError, UnicodeDecodeError):
                    pass

    return changed


def extract_functions(code, filepath="unknown"):
    if not code:
        return {}

    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return {
            '__SYNTAX_ERROR__' : {
                'error': True,
                'message': str(e),
                'line': e.lineno if e.lineno else 'unknown',
                'file': filepath
            }
        }

    functions = {}

    class Analyzer(ast.NodeVisitor):

        def __init__(self):
            self.current_class = None
            self.function_depth = 0


        def visit_ClassDef(self, node):
            previous = self.current_class
            self.current_class = node.name
            self.generic_visit(node)
            self.current_class = previous

        def visit_FunctionDef(self, node):

            if self.function_depth == 0:

                params = [arg.arg for arg in node.args.args]

                if node.args.vararg:
                    params.append(f"*{node.args.vararg.arg}")   

                for kwarg in node.args.kwonlyargs:
                    params.append(kwarg.arg)

                if node.args.kwarg:
                    params.append(f"**{node.args.kwarg.arg}")

                defaults = []
                num_defaults = len(node.args.defaults)
                if num_defaults > 0:
                    defaulted_params = node.args.args[-num_defaults:]
                    for param, default in zip(defaulted_params, node.args.defaults):
                        if isinstance(default, ast.Constant):
                            defaults.append(f"{param.arg}={repr(default.value)}")
                        elif isinstance(default, ast.Name):
                            defaults.append(f"{param.arg}={default.id}")

                for kwarg, kw_default in zip(
                    node.args.kwonlyargs, node.args.kw_defaults
                ):
                    if kw_default is not None:
                        if isinstance(kw_default, ast.Constant):
                            defaults.append(f"{kwarg.arg}={repr(kw_default.value)}")
                        elif isinstance(kw_default, ast.Name):
                            defaults.append(f"{kwarg.arg}={kw_default.id}")


                direct_calls = []
                self_calls = []
                method_calls = []
                for child in ast.walk(node):
                    if isinstance(child, ast.Call):

                        if isinstance(child.func, ast.Name):
                            direct_calls.append(child.func.id)


                        elif isinstance(child.func, ast.Attribute):
                            attr = child.func.attr
                            obj = child.func.value
                            
                            if isinstance(obj, ast.Name) and obj.id == 'self':
                                self_calls.append(attr)

                            else:
                                method_calls.append(attr)

                display_name = (
                    f"{self.current_class}.{node.name}"
                    if self.current_class
                    else node.name
                )

                functions[display_name] = {
                    'name' : node.name,
                    'display_name' : display_name,
                    'class' : self.current_class,
                    'params' : params,
                    'defaults' : defaults,
                    'calls' : list(set(direct_calls)),
                    'self_calls': list(set(self_calls)),
                    'method_calls' : list(set(method_calls)),
                    'line' : node.lineno
                }

            self.function_depth += 1
            self.generic_visit(node)
            self.function_depth -=1    

        visit_AsyncFunctionDef = visit_FunctionDef

    Analyzer().visit(tree)
    return functions


def get_semantic_changes(changed_files):
    all_changes = {}

    for filepath, versions in changed_files.items():
        old_functions = extract_functions(versions['old'], filepath)
        new_functions = extract_functions(versions['new'], filepath)
        
        if '__SYNTAX_ERROR__' in new_functions:
            error = new_functions['__SYNTAX_ERROR__']
            all_changes[filepath] = {'__SYNTAX_ERROR__': error}
            continue

        if '__SYNTAX_ERROR__' in old_functions:
            del old_functions['__SYNTAX_ERROR__']

        if not old_functions and not new_functions:
            continue

        all_names = set(old_functions) | set(new_functions)
        file_changes = {}

        for name in all_names:
            if name not in old_functions:
                file_changes[name] = {
                    'status' : 'ADDED', 
                    'detail' : new_functions[name]
                }

            elif name not in new_functions:
                file_changes[name] = {
                    'status' : 'DELETED', 
                    'detail' : old_functions[name],
                    'old_detail': old_functions[name]
                }

            else:
                old = old_functions[name]
                new = new_functions[name]
                changes = []

                if old['params'] != new['params']:
                    changes.append(f"Parameters changed: {old['params']} → {new['params']}")

                if old['defaults'] != new['defaults']:
                    changes.append(f"Defaults changed: {old['defaults']} → {new['defaults']}")
                
                added_calls = set(new['calls']) - set(old['calls'])
                removed_calls = set(old['calls']) - set(new['calls'])

                if added_calls:
                    changes.append(f"Now calls: {added_calls}")

                if removed_calls:
                    changes.append(f"No longer calls: {removed_calls}")

                if changes:
                    file_changes[name] = {
                        'status' : 'MODIFIED',
                        'changes' : changes,
                        'old_detail': old,
                        'new_detail': new
                    }

        if file_changes:
            all_changes[filepath] = file_changes

    return all_changes

def get_all_python_files(repo):
    python_files = {}
    repo_path = repo.working_dir

    excluded_files = {
        'engine.py',
        'ripple.py',
        'debug.py',
        'parse_ast.py',
        'read_diff.py',
        'read_commit.py',
        'semantic_diff.py',
        'dependency_graph.py'
    }

    for root, dirs, files in os.walk(repo_path):

        dirs[:] = [
            d for d in dirs
            if not d.startswith('.')
            and d != '__pycache__' 
        ]


        for filename in files:
            if not filename.endswith('.py'):
                continue
            if filename in excluded_files:
                continue

            full_path = os.path.join(root, filename)
            rel_path = os.path.relpath(full_path, repo_path)
            rel_path = rel_path.replace('\\', '/')

            try:
                with open(full_path, 'r', encoding='utf-8') as f:
                    python_files[rel_path] = f.read()
            
            except (IOError, OSError, UnicodeDecodeError):
                pass

    return python_files

def extract_imports(code, filepath="unknown"):

    imports = {
        'modules' : set(),
        'from' : {},
        'names' : set()
    }

    if not code:
        return imports

    try:
        tree = ast.parse(code)
    except (SyntaxError, TypeError):
        return imports

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname if alias.asname else alias.name
                imports['modules'].add(name)
                imports['names'].add(name)

        elif isinstance(node, ast.ImportFrom):
            module = node.module or ''
            if module not in imports['from']:
                imports['from'][module] = set()

            for alias in node.names:
                name = alias.asname if alias.asname else alias.name
                imports['from'][module].add(name)
                imports['names'].add(name)

    return imports


def build_import_graph(all_functions, all_file_contents):

    import_graph = {}

    for filepath, content in all_file_contents.items():
        imports = extract_imports(content, filepath)
        import_graph[filepath] = set()

        for other_filepath in all_file_contents:
            if other_filepath == filepath:
                continue

            module_name = os.path.splitext(
                os.path.basename(other_filepath)
            )[0]

            if (module_name in imports['modules'] or
                module_name in imports['from']):
                import_graph[filepath].add(other_filepath)

    return import_graph

def build_full_graph(repo, file_contents=None):

    commit = repo.head.commit
    G = nx.DiGraph()
    all_functions = {}

    def traverse(tree, path = ""):
        for item in tree:
            item_path = f"{path}/{item.name}" if path else item.name

            if item.type == 'blob' and item.name.endswith('.py'):
                try:
                    content = item.data_stream.read().decode('utf-8')
                    functions = extract_functions(content, item_path)

                    if '__SYNTAX_ERROR__' in functions:
                        continue

                    for fname, fdata in functions.items():
                        key = f"{item_path}::{fname}"
                        all_functions[key] = {
                            'name' : fdata['name'],
                            'display_name': fdata.get('display_name', fname),
                            'file' : item_path,
                            **fdata
                        }
                
                except (AttributeError, UnicodeDecodeError, TypeError):
                    pass

            elif item.type == 'tree':
                traverse(item, item_path)

    traverse(commit.tree)

    for key, data in all_functions.items():
        G.add_node(
            key, 
            name= data['name'],
            display_name = data.get('display_name', data['name']), 
            file= data['file']
        )

    name_index = {}
    
    for key, data in all_functions.items():
        raw = data['name']
        if raw not in name_index:
            name_index[raw] = []
        name_index[raw].append(key)

    imports_by_file = {}
    module_imports_by_file = {}

    if file_contents:
        for filepath, content in file_contents.items():
            imp = extract_imports(content, filepath)
            imports_by_file[filepath] = imp['from']
            module_imports_by_file[filepath] = imp['modules']

    for key, data in all_functions.items():
        current_class = data.get('class')
        this_file = data.get('file', '')

        for call in data.get('calls', []):
            for other_key in name_index.get(call, []):
                if other_key == key:
                    continue
                other_file = all_functions[other_key].get('file', '')

                if other_file == this_file:
                    G.add_edge(key, other_key)
                    continue

                other_module = os.path.splitext(
                    os.path.basename(other_file)
                )[0]
                
                imported_names = imports_by_file.get(
                    this_file, {}
                ).get(other_module, set())


                if (call in imported_names or
                    other_module in module_imports_by_file.get(this_file, set())):
                    G.add_edge(key, other_key)

        for call in data.get('self_calls', []):
            for other_key in name_index.get(call, []):
                if other_key != key:
                    other_class = all_functions[other_key].get('class')
                    if other_class == current_class:
                        G.add_edge(key, other_key)

        for call in data.get('method_calls', []):
            for other_key in name_index.get(call, []):
                if other_key == key:
                    continue
                other_class = all_functions[other_key].get('class')
                other_file = all_functions[other_key].get('file', '')

                if other_class is None:
                    if other_file == this_file:
                        G.add_edge(key, other_key)
                    else:
                        other_module = os.path.splitext(
                            os.path.basename(other_file)
                        )[0]
                        imported_names = imports_by_file.get(
                            this_file, {}
                        ).get(other_module, set())
                        if (call in imported_names or
                            other_module in module_imports_by_file.get(
                                this_file, set()
                            )):
                            G.add_edge(key, other_key)
                

    return G, all_functions

def build_staged_graph(repo, file_contents=None):

    G = nx.DiGraph()
    all_functions = {}
    repo_path = repo.working_dir

    excluded_files = {
        'engine.py',
        'parse_ast.py',
        'ripple.py',
        'debug.py',
        'read_diff.py',
        'read_commit.py',
        'semantic_diff.py',
        'dependency_graph.py'
    }

    for root, dirs, files in os.walk(repo_path):
        dirs[:] = [
            d for d in dirs
            if not d.startswith('.')
            and d != '__pycache__'
        ]

        for filename in files:
            if not filename.endswith('.py'):
                continue

            if filename in excluded_files:
                continue

            full_path = os.path.join(root, filename)
            rel_path = os.path.relpath(full_path, repo_path)
            rel_path = rel_path.replace('\\', '/')

            try:
                with open(full_path, 'r', encoding='utf-8') as f:
                    content = f.read()

                functions = extract_functions(content, rel_path)
                if '__SYNTAX_ERROR__' in functions:
                    continue

                for fname, fdata in functions.items():
                    key = f"{rel_path}::{fname}"
                    all_functions[key] = {
                        **fdata,
                        'name': fdata['name'],
                        'display_name': fdata.get('display_name', fname),
                        'file': rel_path,
                    }
            except (IOError, OSError, UnicodeDecodeError, TypeError):
                pass

    for key, data in all_functions.items():
        G.add_node(
            key, 
            name = data['name'], 
            display_name = data.get('display_name', data['name']), 
            file = data['file']
        )

    name_index = {}
    for key, data in all_functions.items():
        raw = data['name']
        if raw not in name_index:
            name_index[raw] = []
        name_index[raw].append(key)

    imports_by_file = {}
    module_imports_by_file = {}

    if file_contents:
        for filepath, content in file_contents.items():
            imp = extract_imports(content, filepath)
            imports_by_file[filepath] = imp['from']
            module_imports_by_file[filepath] = imp['modules']

    for key, data in all_functions.items():
        current_class = data.get('class')
        this_file = data.get('file', '')

        for call in data.get('calls', []):
            for other_key in name_index.get(call, []):
                if other_key == key:
                    continue
                other_file = all_functions[other_key].get('file', '')

                if other_file == this_file:
                    G.add_edge(key, other_key)
                    continue

                other_module = os.path.splitext(
                    os.path.basename(other_file)
                )[0]
                imported_names = imports_by_file.get(
                    this_file, {}
                ).get(other_module, set())


                if (call in imported_names or
                    other_module in module_imports_by_file.get(this_file, set())):
                    G.add_edge(key, other_key)

        for call in data.get('self_calls', []):
            for other_key in name_index.get(call, []):
                if other_key != key:
                    other_class = all_functions[other_key].get('class')
                    if other_class == current_class:
                        G.add_edge(key, other_key)

        for call in data.get('method_calls', []):
            for other_key in name_index.get(call, []):
                if other_key == key:
                    continue
                other_class = all_functions[other_key].get('class')
                other_file = all_functions[other_key].get('file', '')

                if other_class is None:
                    if other_file == this_file:
                        G.add_edge(key, other_key)
                    else:
                        other_module = os.path.splitext(
                            os.path.basename(other_file)
                        )[0]
                        imported_names = imports_by_file.get(
                            this_file, {}
                        ).get(other_module, set())
                        
                        if (call in imported_names or
                            other_module in module_imports_by_file.get(
                                this_file, set()
                            )):
                            G.add_edge(key, other_key)
                        
    return G, all_functions

def extract_import_aliases(code):
    aliases = {}

    if not code:
        return aliases

    try:
        tree = ast.parse(code)
    except (SyntaxError, TypeError):
        return aliases

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name

        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    aliases[alias.asname] = alias.name

    return aliases

def find_call_sites(func_name, all_files):

    call_sites = []

    raw_name = func_name.split('.')[-1] if '.' in func_name else func_name

    for filepath, content in all_files.items():

        if not content:
            continue

        aliases = extract_import_aliases(content)

        reverse_aliases = {}
        for alias, original in aliases.items():
            if original not in reverse_aliases:
                reverse_aliases[original] = []
            reverse_aliases[original].append(alias)

        names_to_find = {raw_name}
        if raw_name in reverse_aliases:
            for alias in reverse_aliases[raw_name]:
                names_to_find.add(alias)

        try:
            tree = ast.parse(content)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = None
                    if isinstance(node.func, ast.Name):
                        name = node.func.id
                    elif isinstance(node.func, ast.Attribute):
                        name = node.func.attr

                    if name in names_to_find:
                        has_starred = any(
                            isinstance(a, ast.Starred) for a in node.args
                        )
                        has_double_starred = any(
                            kw.arg is None for kw in node.keywords
                        )
                        if has_starred or has_double_starred:
                            total = None
                            args_display = "variable args (*args/**kwargs)"
                        else:
                            total = len(node.args) + len(node.keywords)
                            args_display = str(total)

                        used_name = name
                        call_sites.append({
                            'file': filepath,
                            'line': node.lineno,
                            'args_count': len(node.args),
                            'kwargs_count': len(node.keywords),
                            'total_args': total,
                            'args_display': args_display,
                            'via_alias': used_name if used_name != raw_name else None 
                        })
        except (SyntaxError, TypeError):
            pass

    return call_sites

def check_call_sites(semantic_changes, all_files):
    issues = {}

    for filepath, changes in semantic_changes.items():

        if '__SYNTAX_ERROR__' in changes:
            continue

        for func_name, change_data in changes.items():
            status = change_data['status']
            func_issues = []

            if status == 'DELETED':
                sites = find_call_sites(func_name, all_files)
                if sites:
                    func_issues.append({
                        'severity': 'CRITICAL',
                        'type': 'DANGLING_REFERENCE',
                        'message': (
                            f"'{func_name}' was deleted but is still "
                            f"called in {len(sites)} location(s)"
                        ),
                        'sites': sites
                    })

            elif status == 'MODIFIED':
                old_params = change_data.get('old_detail', {}).get('params', [])
                new_params = change_data.get('new_detail', {}).get('params', [])
                new_defaults = change_data.get('new_detail', {}).get('defaults', [])

                if old_params != new_params:

                    has_variadic = any(p.startswith('*') for p in new_params)
                    if has_variadic:
                        continue

                    non_variadic = [
                        p for p in new_params
                        if not p.startswith('*')
                        and p != 'self'
                    ]

                    required = max(0, len(non_variadic) - len(new_defaults))
                    maximum = len([p for p in new_params if p != 'self'])

                    sites = find_call_sites(func_name, all_files)

                    for site in sites:

                        if site['total_args'] is None:
                            continue
                
                        passed = site['total_args']
                        if passed < required or passed > maximum:
                            func_issues.append({
                                'severity': 'CRITICAL',
                                'type': 'ARGUMENT_MISMATCH',
                                'message': (
                                    f"'{func_name}' now requires {required}-{maximum} "
                                    f"argument(s) but is called with {passed} "
                                    f"in {site['file']} at line {site['line']}"
                                ),
                                'sites': [site]
                            })

            if func_issues:
                if func_name in issues:
                    issues[func_name].extend(func_issues)
                else:
                    issues[func_name] = func_issues

    return issues

def get_blast_radius(G, all_functions, changed_function_name):

    changed_keys = [
        key for key, data in all_functions.items()
        if data.get('display_name', data['name']) == changed_function_name
    ]

    if not changed_keys:
        return []

    affected = set()
    for changed_key in changed_keys:
        if changed_key in G:
            affected |= nx.ancestors(G, changed_key)
            
    return [
        {
            'name': G.nodes[n].get('name', 'unknown'), 
            'display_name': G.nodes[n].get('display_name', G.nodes[n].get('name', 'unknown')),
            'file': G.nodes[n].get('file', 'unknown')
        }
        for n in affected
    ]

def generate_commit_message(semantic_changes, call_issues,
                            G_head, funcs_head,
                            G_staged, funcs_staged):

    added    = []
    modified = []
    deleted  = []
    errors   = []

    for filepath, changes in semantic_changes.items():

        if '__SYNTAX_ERROR__' in changes:
            errors.append(filepath)
            continue

        for func_name, change_data in changes.items():
            status = change_data['status']
            detail = (
                change_data.get('detail') or
                change_data.get('old_detail') or
                {}
            )
            display = detail.get('display_name', func_name)

            if status == 'ADDED':
                params = change_data['detail'].get('params', [])
                blast  = get_blast_radius(G_staged, funcs_staged, func_name)
                added.append({
                    'name'  : display,
                    'params': params,
                    'file'  : filepath,
                    'blast' : blast
                })

            elif status == 'DELETED':
                params = change_data['detail'].get('params', [])
                issues = call_issues.get(func_name, [])
                blast  = get_blast_radius(G_head, funcs_head, func_name)
                deleted.append({
                    'name'  : display,
                    'params': params,
                    'file'  : filepath,
                    'issues': issues,
                    'blast' : blast
                })

            elif status == 'MODIFIED':
                changes_list = change_data.get('changes', [])
                blast        = get_blast_radius(G_head, funcs_head, func_name)
                modified.append({
                    'name'   : display,
                    'changes': changes_list,
                    'file'   : filepath,
                    'blast'  : blast
                })

    total_changes = len(added) + len(modified) + len(deleted)

    if total_changes == 1:

        if added:
            item      = added[0]
            params    = [p for p in item['params'] if p != 'self']
            param_str = f"({', '.join(params)})" if params else "()"
            file_name = os.path.basename(item['file']).replace('.py', '')
            subject   = f"add {item['name']}{param_str} to {file_name}"

            if item['blast']:
                affected = [b['display_name'] for b in item['blast'][:4]]
                body     = f"  affects: {', '.join(affected)}"
                return subject + "\n\n" + body
            return subject

        elif modified:
            item      = modified[0]
            file_name = os.path.basename(item['file']).replace('.py', '')
            subject   = f"modify {item['name']}() in {file_name}"

            detail_parts = []
            for change in item['changes']:
                detail_parts.append(f"  → {change}")

            if item['blast']:
                affected = [b['display_name'] for b in item['blast'][:4]]
                detail_parts.append(f"  affects: {', '.join(affected)}")

            if detail_parts:
                return subject + "\n\n" + "\n".join(detail_parts)
            return subject

        elif deleted:
            item      = deleted[0]
            params    = [p for p in item['params'] if p != 'self']
            param_str = f"({', '.join(params)})" if params else "()"
            file_name = os.path.basename(item['file']).replace('.py', '')
            subject   = f"remove {item['name']}{param_str} from {file_name}"

            detail_parts = []
            if item.get('issues'):
                detail_parts.append(
                    f"  WARNING: still called in "
                    f"{len(item['issues'])} location(s)"
                )
            elif item['blast']:
                affected = [b['display_name'] for b in item['blast'][:4]]
                detail_parts.append(f"  was used by: {', '.join(affected)}")

            if detail_parts:
                return subject + "\n\n" + "\n".join(detail_parts)
            return subject

    if not added and not modified and not deleted:
        return "chore: minor changes"

    action_parts = []
    if added:
        n = len(added)
        action_parts.append(f"add {n} function{'s' if n > 1 else ''}")
    if modified:
        n      = len(modified)
        suffix = (
            f" function{'s' if n > 1 else ''}"
            if not added and not deleted
            else ""
        )
        action_parts.append(f"modify {n}{suffix}")
    if deleted:
        n      = len(deleted)
        suffix = (
            f" function{'s' if n > 1 else ''}"
            if not added and not modified
            else ""
        )
        action_parts.append(f"remove {n}{suffix}")
    if errors:
        action_parts.append("fix syntax errors")

    file_change_count = {}
    for item in added + modified + deleted:
        fname = os.path.basename(item['file']).replace('.py', '')
        file_change_count[fname] = file_change_count.get(fname, 0) + 1

    sorted_files = sorted(
        file_change_count.keys(),
        key     = lambda f: file_change_count[f],
        reverse = True
    )

    file_str = (
        f" in {', '.join(sorted_files)}"
        if len(sorted_files) <= 3
        else f" across {len(sorted_files)} files"
    )

    subject = ", ".join(action_parts) + file_str

    detail_lines = []

    for item in added:
        params    = [p for p in item['params'] if p != 'self']
        param_str = f"({', '.join(params)})" if params else "()"
        line      = f"  add:     {item['name']}{param_str}"
        if item['blast']:
            affected = [b['display_name'] for b in item['blast'][:4]]
            line += f" — affects {', '.join(affected)}"
        detail_lines.append(line)

    for item in modified:
        detail_lines.append(f"  change:  {item['name']}()")
        for change in item['changes']:
            detail_lines.append(f"           → {change}")
        if item['blast']:
            affected = [b['display_name'] for b in item['blast'][:4]]
            detail_lines.append(
                f"           affects: {', '.join(affected)}"
            )

    for item in deleted:
        params    = [p for p in item['params'] if p != 'self']
        param_str = f"({', '.join(params)})" if params else "()"
        line      = f"  remove:  {item['name']}{param_str}"
        if item.get('issues'):
            line += (
                f" — WARNING: still called in "
                f"{len(item['issues'])} location(s)"
            )
        elif item['blast']:
            affected = [b['display_name'] for b in item['blast'][:4]]
            line += f" (was used by {', '.join(affected)})"
        detail_lines.append(line)

    if detail_lines:
        return subject + "\n\n" + "\n".join(detail_lines)

    return subject
def run_engine():
    
    try:
        repo = git.Repo('.')
    except git.InvalidGitRepositoryError:
        print("Error: Not a Git repository.")
        return 1

    print("=" *55)
    print(" RIPPLE - SEMANTIC COMMIT ANALYSIS ENGINE")
    print("=" *55)

    changed_files = get_changed_files(repo)

    if not changed_files:
        print("\nNo Python files changed in this commit")
        print("=" *55)
        return 0

    semantic_changes = get_semantic_changes(changed_files)

    if not semantic_changes:
        print("\nNo semantic changes detected")
        print("=" *55)
        return 0

    all_files = get_all_python_files(repo)
    try:
        G_head, funcs_head = build_full_graph(repo, all_files)
    except ValueError:
        G_head = nx.DiGraph()
        funcs_head = {}

    has_additions = any(
        any(
            v.get('status') == 'ADDED'
            for v in changes.values()
        )
        for changes in semantic_changes.values()
        if '__SYNTAX_ERROR__' not in changes
    )

    if has_additions:
        G_staged, funcs_staged = build_staged_graph(repo, all_files)
    else:
        G_staged = nx.DiGraph()
        funcs_staged = {}

    call_issues = check_call_sites(semantic_changes, all_files)

    highest_severity = "INFO"

    for filepath, changes in semantic_changes.items():
        print(Fore.CYAN + Style.BRIGHT + f"\nFile: {filepath}" + Style.RESET_ALL)
        print("-" * 40)

        if '__SYNTAX_ERROR__' in changes:
            error = changes['__SYNTAX_ERROR__']
            line = error.get('line', 'unknown')
            message = error.get('message', 'could not parse file')
            print(f"\n [🔴 CRITICAL] Syntax error - cannot parse this file")
            print(f" Line {line}: {message}")
            print(f" Fix the syntax error before committing")
            highest_severity = "CRITICAL"
            continue

        for func_name, change_data in changes.items():
            status = change_data['status']

            if status == 'ADDED':
                blast = get_blast_radius(G_staged, funcs_staged, func_name)
            else:
                blast = get_blast_radius(G_head, funcs_head, func_name)
        
        
            func_call_issues = call_issues.get(func_name, [])
            has_critical = any(
                i['severity'] == 'CRITICAL' for i in func_call_issues
            )

            if has_critical:
                severity = 'CRITICAL'

            elif len(blast) >= 1:
                severity = "WARN"

            else:
                severity = "INFO"

            if severity == "CRITICAL":
                highest_severity = "CRITICAL"

            elif severity == "WARN" and highest_severity != "CRITICAL":
                highest_severity = "WARN"

            icons = {
                'CRITICAL': Fore.RED + Style.BRIGHT + "🔴 CRITICAL" + Style.RESET_ALL,
                'WARN': Fore.YELLOW + Style.BRIGHT + "🟠 WARN" + Style.RESET_ALL,
                'INFO': Fore.GREEN + Style.BRIGHT + "🟢 INFO" + Style.RESET_ALL
            }
            
            detail = (
                change_data.get('detail') or
                change_data.get('old_detail') or
                {}
            )
            display = detail.get('display_name', func_name)

            print(f"\n [{icons[severity]}] [{status}] {display}()")

            if status == "MODIFIED":
                for c in change_data['changes']:
                    print(f"   → {c}")

            elif status == 'ADDED':
                params = change_data['detail'].get('params', [])
                print(f"   → Parameters: {params}")

            elif status == 'DELETED':
                params = change_data['detail'].get('params', [])
                print(f"   → Had parameters: {params}")

            if func_call_issues:
                print(Fore.RED + "\n Real breakage detected:" + Style.RESET_ALL)
                for issue in func_call_issues:
                    print(f"  {issue['message']}")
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
                print(f"\n Blast radius - {len(blast)} function(s) affected:")
                for affected in blast:
                    print(
                        f"    - {affected['display_name']}() " 
                        f"in {affected['file']}"
                    )

            else:
                print(f"   No other functions depend on this")          

    print("\n" + "=" * 55)
    
    if highest_severity == "CRITICAL":
        print(Fore.RED + Style.BRIGHT + "🔴 COMMIT BLOCKED" + Style.RESET_ALL)
        print(Fore.RED + " Fix the issues above before committing" + Style.RESET_ALL)
        print(Fore.RED + " Use --no-verify to override if intentional" + Style.RESET_ALL)
        print("=" * 55)
        return 1

    elif highest_severity == "WARN":
        print(Fore.YELLOW + Style.BRIGHT + "🟠 WARNINGS FOUND - Commit allowed" + Style.RESET_ALL)
        print(Fore.YELLOW + " Other functions depend on these changes." + Style.RESET_ALL)
        print(Fore.YELLOW + " Review the warnings above before pushing" + Style.RESET_ALL)
        print("=" * 55)
        return 0
    
    else:
        print(Fore.GREEN + Style.BRIGHT + "🟢 All checks passed" + Style.RESET_ALL)
        print("=" * 55)
        return 0


import sys
if __name__ == "__main__":
    sys.exit(run_engine())
                
                





