"""The entries of a mirror list (.github/mirror/mirrored-images.yaml) read as text, so that rewriting one keeps the comments around it."""
import re


def entries(lines: list[str]):
    """(line index, registry/repository, value) of every `- "<value>"` line of the list."""
    registry = repo = None
    for i, line in enumerate(lines):
        if match := re.match(r"^(\S+):$", line):
            registry = match[1]
        elif match := re.match(r"^    (\S+):$", line):
            repo = match[1]
        elif match := re.match(r'^      - "([^"]+)"', line):
            yield i, f"{registry}/{repo}", match[1]


def digest_entry(digest: str, tag: str) -> str:
    """The line of an image that a manifest pins by digest; the tag is a comment for Renovate and the reader."""
    return f'      - "{digest}" # {tag}'
