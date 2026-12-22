"""Small structural lexer shared by the JS and GDScript readers."""

import re
from dataclasses import dataclass

WORD = re.compile(r"[a-zA-Z_$#][\w$]*")
ASSIGN = set("= := += -= *= /= %= **= ++ -- &&= ||= ??= &= |= ^= <<= >>= >>>=".split())
ASSIGN_PATTERN = "|".join(re.escape(op) for op in sorted(ASSIGN, key=lambda op: (-len(op), op)))
TOKEN = re.compile(
    r"\s+|[a-zA-Z_$#][\w$]*|\d+(?:\.\d+)?|=>|\?\.|\.\.\.|[<>!=]==?|"
    rf"{ASSIGN_PATTERN}|.",
    re.S,
)
REGEX = re.compile(r"/(?:\\[^\n]|\[(?:\\.|[^\]\\\n])*\]|[^/\n\\[])+/[a-z]*")


@dataclass(frozen=True, slots=True)
class Token:
    value: str
    line: int
    column: int
    template_text: str = ""

    @property
    def end_line(self):
        return self.line + self.value.count("\n")

    @property
    def literal(self):
        if self.value[0] in "'\"\x60" and self.value[0] == self.value[-1]:
            return self.value[1:-1]
        return None


def _end(text, start, delim):
    i = start
    while i < len(text):
        if text.startswith(delim, i):
            return i + len(delim)
        if delim == "\x60" and text.startswith("\x24{", i):
            return i
        i += 2 if text[i] == "\\" else 1
    raise ValueError("unterminated string")


def lex(text: str, *, godot=False) -> list[Token]:
    """Keep literal arguments, ignoring comments, regex bodies and template text."""
    result = []
    i, line, col = 0, 1, 0
    depth = 0
    interpolations = []
    resume = False
    while i < len(text):
        c = text[i]
        keep = True
        marker = None
        prev = result[-1].value if result else ""
        if resume or c == "\x60":
            j = _end(text, i if resume else i + 1, "\x60")
            keep = not resume
            if text.startswith("\x24{", j):
                # Mark both ends of the template so an arrow's first interpolation
                # cannot be mistaken for its block body. Keep expressions visible.
                if not resume:
                    result.append(Token("\x60", line, col))
                interpolations.append(depth)
                depth += 1
                marker = "{"
                j += 2
                keep = False
            elif resume:
                marker = "\x60"
            resume = False
        elif (godot and c == "#") or (not godot and text.startswith("//", i)):
            j = text.find("\n", i)
            if j < 0:
                break
            keep = False
        elif not godot and text.startswith("/*", i):
            j = text.find("*/", i + 2) + 2
            if j == 1:
                raise ValueError("unterminated comment")
            keep = False
        elif c in "'\"":
            delim = c * 3 if godot and text.startswith(c * 3, i) else c
            j = _end(text, i + len(delim), delim)
        elif (
            not godot
            and c == "/"
            and prev
            in {
                "",
                "(",
                "[",
                "{",
                "=",
                ",",
                ":",
                "!",
                "?",
                "return",
                "=>",
                "&",
                "|",
                ";",
                "}",
                "typeof",
                "instanceof",
            }
            and (pattern := REGEX.match(text, i))
        ):
            j = pattern.end()
        else:
            j = TOKEN.match(text, i).end()
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if interpolations and depth == interpolations[-1]:
                    interpolations.pop()
                    resume = True
        part = text[i:j]
        if keep and not part.isspace():
            result.append(Token(part, line, col))
        if "\n" in part:
            line += part.count("\n")
            col = len(part.rsplit("\n", 1)[1])
        else:
            col += j - i
        if marker:
            # Keep names in the text between expressions for dead-helper checks.
            # Fragments are neither executable code nor complete literal selectors.
            fragment = part[:-2] if marker == "{" else part[:-1]
            result.append(Token(marker, line, col - 1, fragment))
        i = j
    if resume:
        raise ValueError("unterminated string")
    return result


def pairs(tokens: list[Token]) -> dict[int, int]:
    stack = []
    matches = {}
    close = {")": "(", "}": "{", "]": "["}
    for i, token in enumerate(tokens):
        if token.value in close.values():
            stack.append(i)
        elif token.value in close:
            if not stack or tokens[stack[-1]].value != close[token.value]:
                raise ValueError(f"unmatched delimiter on line {token.line}")
            start = stack.pop()
            matches[start] = i
            matches[i] = start
    if stack:
        raise ValueError(f"unclosed delimiter on line {tokens[stack[-1]].line}")
    return matches


def mentions(tokens):
    for token in tokens:
        if WORD.fullmatch(token.value):
            yield token.value
        elif text := token.literal or token.template_text:
            yield from re.findall(r"[a-zA-Z_$#][\w$]*", text)
