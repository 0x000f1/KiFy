import re
from typing import Any, List, Optional

_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|\(|\)|[^\s()]+')


def parse_sexp(text: str) -> List[Any]:
    stack: List[List[Any]] = [[]]
    for tok in _TOKEN_RE.findall(text):
        if tok == "(":
            node: List[Any] = []
            stack[-1].append(node)
            stack.append(node)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        elif tok.startswith('"') and tok.endswith('"'):
            stack[-1].append(tok[1:-1].replace('\\"', '"'))
        else:
            stack[-1].append(tok)
    return stack[0]


def find_child(node: List[Any], tag: str) -> Optional[List[Any]]:
    for item in node[1:]:
        if isinstance(item, list) and item and item[0] == tag:
            return item
    return None


def find_children(node: List[Any], tag: str) -> List[List[Any]]:
    return [item for item in node[1:] if isinstance(item, list) and item and item[0] == tag]
