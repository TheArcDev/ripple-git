import ast
import pytest
from ripple.engine import extract_functions, check_call_sites, get_semantic_changes

def test_extract_functions_basic():
    code = '''
def greet(name):
    return "Hello " + name

def add(a, b):
    return a + b
'''

    result = extract_functions(code, 'test.py')
    assert 'greet' in result
    assert 'add' in result
    assert result['greet']['params'] == ['name']
    assert result['add']['params'] == ['a', 'b']


def test_extract_functions_class():
    code = '''
class UserService:
    def authenticate(self, username, password):
        return True
'''

    result = extract_functions(code, 'test.py')
    assert 'UserService.authenticate' in result
    assert result['UserService.authenticate']['class'] == 'UserService'

def test_extract_functions_async():
    code = '''
async def fetch_user(user_id):
    return {"id": user_id}
'''

    result = extract_functions(code, 'test.py')
    assert 'fetch_user' in result

def test_extract_functions_nested_invisible():
    code = '''
def outer():
    def inner():
        return True
    return inner()
'''

    result = extract_functions(code, 'test.py')
    assert 'outer' in result
    assert 'inner' not in result

def test_extract_functions_syntax_error():
    code = '''
def broken(a, b
    return a + b
'''

    result = extract_functions(code, 'test.py')
    assert '__SYNTAX_ERROR__' in result

def test_extract_functions_starred_args():
    code = '''
def process(*args, **kwargs):
    return list(args)
'''

    result = extract_functions(code, 'test.py')
    assert '*args' in result['process']['params']
    assert '**kwargs' in result['process']['params']

def test_dangling_reference_detected():
    old_code = '''
def generate_token(username):
    return "token_"+ username

def login(username):
    return generate_token(username)
'''

    new_code = '''
def login(username):
    return generate_token(username)
'''

    changed_files = {
        'auth.py' : {'old' : old_code, 'new' : new_code}
    }
    from ripple.engine import get_semantic_changes
    changes = get_semantic_changes(changed_files)
    assert 'auth.py' in changes
    assert 'generate_token' in changes['auth.py']
    assert changes['auth.py']['generate_token']['status'] == 'DELETED'
