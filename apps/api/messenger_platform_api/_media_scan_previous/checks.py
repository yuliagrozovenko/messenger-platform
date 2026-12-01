"""Frozen bounded CHECK Boolean parser from the approved restore guard.

Only associative AND/OR is flattened. Mixed precedence and opaque SQL leaves
remain distinct; unsupported syntax keeps the exact original definition.
"""
import json


def _boolean_parts(expression, operator):
    """Split only unquoted SQL Boolean operators outside every parenthesis."""
    parts, start, depth, quote, position = [], 0, 0, None, 0
    while position < len(expression):
        char = expression[position]
        if quote:
            if char == quote:
                if position + 1 < len(expression) and expression[position + 1] == quote:
                    position += 2
                    continue
                quote = None
        elif char in "'\"":
            quote = char
        elif char == '(':
            depth += 1
        elif char == ')':
            depth -= 1
            if depth < 0:
                raise ValueError('invalid_catalog_check_expression')
        elif depth == 0 and expression[position:position+len(operator)] == operator:
            before = expression[position-1] if position else ''
            after = expression[position+len(operator):position+len(operator)+1]
            if not (before.isalnum() or before in '_$') and not (after.isalnum() or after in '_$'):
                parts.append(expression[start:position].strip())
                position += len(operator)
                start = position
                continue
        position += 1
    if quote or depth != 0:
        raise ValueError('invalid_catalog_check_expression')
    return [*parts, expression[start:].strip()] if parts else [expression]


def canonical_check_definition(definition):
    """Flatten associative AND/OR only; leaves and mixed grouping remain exact.

pg_dump reparses BETWEEN-expanded nested AND nodes into one AND node. Removing
all parentheses would also erase security-relevant mixed AND/OR precedence.
This bounded catalog parser keeps SQL literals/casts/functions opaque and uses
an explicit Boolean tree. Unsupported CASE/escaped-string syntax fails closed
to exact original-text comparison rather than guessing semantic equivalence.
"""
    if (not definition.startswith('CHECK ') or 'CASE ' in definition or "E'" in definition
            or '$$' in definition or len(definition) > 65536):
        return definition

    def tree(expression):
        expression = expression.strip()
        while expression.startswith('(') and expression.endswith(')'):
            candidate = expression[1:-1]
            try:
                _boolean_parts(candidate, 'OR')
            except ValueError:
                break  # The first/last parentheses do not enclose the whole expression.
            expression = candidate.strip()
        for operator in ('OR', 'AND'):
            parts = _boolean_parts(expression, operator)
            if len(parts) > 1:
                children = []
                for part in parts:
                    child = tree(part)
                    children.extend(child[1:]) if child[0] == operator else children.append(child)
                return [operator, *children]
        return ['leaf', expression]

    try:
        return json.dumps(tree(definition[6:]), separators=(',', ':'))
    except (ValueError, RecursionError):
        return definition
