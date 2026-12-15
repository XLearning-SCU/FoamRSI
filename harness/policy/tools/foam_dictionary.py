"""Read OpenFOAM dictionaries while retaining source offsets for precise edits."""

import re

NUMBER_PATTERN = re.compile(r"^[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?$")


class Entry:
    __slots__ = ("key", "block", "children", "value_start", "value_end", "path")

    def __init__(self, key, block=False):
        self.key = key
        self.block = block
        self.children = []
        self.value_start = None
        self.value_end = None
        self.path = ()


def unquote(word):
    if len(word) >= 2 and word[0] == '"' and word[-1] == '"':
        return word[1:-1]
    return word


_VALUE_DIRECTIVE = re.compile(r"#(?:calc|neg|codeStream|eval)\b")
_INCLUDE_FUNC = re.compile(r'#includeFunc[ \t]+(?:"(?:\\.|[^"\\])*"|[^\s(){};]+)')


def tokenize(text):
    """Split dictionary text into (kind, text, start, end) tokens.

    Comments are skipped; a '#' directive is one word token to end of line.
    """
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated block comment")
            i = j + 2
            continue
        if ch == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == '"':
                    j += 1
                    break
                j += 1
            else:
                raise ValueError("unterminated quoted string")
            tokens.append(("word", text[i:j], i, j))
            i = j
            continue
        if text.startswith("#{", i):
            end = text.find("#}", i + 2)
            if end < 0:
                raise ValueError("unterminated OpenFOAM code block")
            end += 2
            tokens.append(("word", text[i:end], i, end))
            i = end
            continue
        if ch == "#" and (directive := _VALUE_DIRECTIVE.match(text, i)):
            j = directive.end()
            tokens.append(("word", text[i:j], i, j))
            i = j
            continue
        if ch == "#" and (function := _INCLUDE_FUNC.match(text, i)):
            # Tokenize the optional argument list normally, including across lines.
            j = function.end()
            tokens.append(("word", text[i:j], i, j))
            i = j
            continue
        if ch == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            tokens.append(("word", text[i:j].rstrip(), i, j))
            i = j
            continue
        if ch in "{}();":
            tokens.append(("punct", ch, i, i + 1))
            i += 1
            continue
        j = i
        while j < n and text[j] not in ' \t\r\n{}();"':
            if text.startswith("//", j) or text.startswith("/*", j):
                break
            j += 1
        tokens.append(("word", text[i:j], i, j))
        i = j
    return tokens


def parse_entries(tokens, text, start=0, parent_path=(), *, for_edit=False):
    """Return entries and the next token index.

    Read-only comparisons include inherited macros and valueless flags.
    Editing skips inherited keys and leaves flags without a writable span.
    """
    entries = []
    pos = start
    n = len(tokens)
    while pos < n:
        kind, word, s, e = tokens[pos]
        if kind == "punct":
            if word == "}":
                return entries, pos + 1
            pos += 1
            continue
        key = unquote(word)
        key_s, key_e = s, e
        pos += 1
        # In fvSchemes div(phi,U) is a keyword; CH2(S) can name a species block.
        if pos < n and tokens[pos][1] == "(" and tokens[pos][2] == e:
            depth = 0
            end = pos
            while end < n and tokens[end][2] == tokens[end - 1][3]:
                token = tokens[end][1]
                depth += (token == "(") - (token == ")")
                end += 1
                if depth == 0:
                    if (parent_path and parent_path[-1].endswith("Schemes")) or (
                        end < n and tokens[end][1] == "{"
                    ):
                        key = text[s : tokens[end - 1][3]]
                        pos = end
                    break
        if pos < n and tokens[pos][0] == "punct" and tokens[pos][1] == "{":
            children, pos = parse_entries(
                tokens, text, pos + 1, parent_path + (key,), for_edit=for_edit
            )
            entry = Entry(key, block=True)
            entry.children = children
            entry.path = parent_path + (key,)
            entries.append(entry)
            continue
        if parent_path == ("fluxRequired",) and pos < n and tokens[pos][1] == ";":
            # OpenFOAM accepts valueless flags such as fluxRequired { p; }.
            entry = Entry(key, block=False)
            if not for_edit:
                entry.value_start = entry.value_end = e
            entry.path = parent_path + (key,)
            entries.append(entry)
            pos += 1
            continue
        if for_edit and word.startswith("$") and pos < n and tokens[pos][1] == ";":
            pos += 1
            continue
        if word.startswith("#"):
            if _INCLUDE_FUNC.fullmatch(word) and pos < n and tokens[pos][1] == "(":
                depth = 1
                pos += 1
                while pos < n and depth:
                    _, token, _, e = tokens[pos]
                    depth += (token == "(") - (token == ")")
                    pos += 1
                if depth:
                    raise ValueError("unterminated #includeFunc arguments")
                key = re.sub(r"\s+", " ", text[s:e])
            entry = Entry(key, block=False)
            entry.value_start = s
            entry.value_end = e
            entry.path = parent_path + (key,)
            entries.append(entry)
            continue
        depth = 0
        val_start = None
        val_end = None
        stop = None
        while pos < n:
            k2, w2, s2, e2 = tokens[pos]
            # Some primitive schemes contain a dictionary before their semicolon.
            if w2 == "{" and val_start is not None:
                braces = 1
                pos += 1
                while pos < n and braces:
                    _, token, _, val_end = tokens[pos]
                    braces += (token == "{") - (token == "}")
                    pos += 1
                if braces:
                    raise ValueError("unterminated dictionary in entry: " + key)
                continue
            if k2 == "punct" and w2 == "(":
                depth += 1
            elif k2 == "punct" and w2 == ")":
                depth -= 1
            elif k2 == "punct" and w2 == ";" and depth == 0:
                stop = ";"
                break
            elif k2 == "punct" and w2 in "{}" and depth == 0:
                stop = w2
                break
            if val_start is None:
                val_start = s2
            val_end = e2
            pos += 1
        if val_start is None:
            # `$name;` macro inheritance carries no literal value of its own.
            if not for_edit and stop == ";" and key.startswith("$"):
                entry = Entry(key, block=False)
                entry.value_start = key_s
                entry.value_end = key_e
                entry.path = parent_path + (key,)
                entries.append(entry)
                pos += 1
                continue
            raise ValueError("entry '%s' has no value" % key)
        entry = Entry(key, block=False)
        entry.value_start = val_start
        entry.value_end = val_end
        entry.path = parent_path + (key,)
        entries.append(entry)
        if pos < n and tokens[pos][0] == "punct" and tokens[pos][1] == ";":
            pos += 1
    return entries, pos


def iter_leaves(entries, prefix=()):
    for entry in entries:
        if entry.block:
            yield from iter_leaves(entry.children, prefix + (entry.key,))
        else:
            yield prefix + (entry.key,), entry


def is_binary(path):
    try:
        with open(path, "rb") as handle:
            return b"\x00" in handle.read(4096)
    except OSError:
        return True


def find_entry(entries, path):
    current = entries
    found = None
    for part in path:
        matches = [entry for entry in current if entry.key == part]
        if len(matches) > 1:
            raise ValueError("ambiguous dictionary path: " + "/".join(path))
        found = matches[0] if matches else None
        if found is None:
            return None
        current = found.children
    return found


def parse_for_edit(tokens, text):
    """Parse literal inputs without exposing inherited keys as edit targets."""
    return parse_entries(tokens, text, for_edit=True)
