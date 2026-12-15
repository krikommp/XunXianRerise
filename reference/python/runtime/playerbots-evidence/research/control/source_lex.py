"""Mask C/C++ comments without changing line numbers; not a preprocessor."""


def mask_comments(source):
    result = list(source)
    state = 'code'
    i = 0
    while i < len(source):
        ch = source[i]
        pair = source[i:i + 2]
        if state == 'code':
            if pair in ('//', '/*'):
                state = 'line' if pair == '//' else 'block'
                result[i:i + 2] = [' ', ' ']
                i += 2
                continue
            if ch in ('"', "'"):
                state = ch
        elif state == 'line':
            if ch == '\n':
                state = 'code'
            else:
                result[i] = ' '
        elif state == 'block':
            if pair == '*/':
                result[i:i + 2] = [' ', ' ']
                state = 'code'
                i += 2
                continue
            if ch not in '\r\n':
                result[i] = ' '
        elif ch == '\\':
            i += 2
            continue
        elif ch == state:
            state = 'code'
        i += 1
    return ''.join(result)
