"""Bound new observations before adding them to otherwise complete history."""

import codecs
from pathlib import Path
import shutil
import tempfile


def render_output(log, size, byte_limit=10000, token_limit=2048, output_dir=None):
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    binary = False
    log.seek(0)
    try:
        while chunk := log.read(65536):
            if b"\0" in chunk or sum(c < 32 and c not in (9, 10, 13, 27) for c in chunk) > max(
                4, len(chunk) // 100
            ):
                binary = True
                break
            decoder.decode(chunk)
        if not binary:
            decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        binary = True
    clipped = size > byte_limit
    log.seek(0)
    if binary:
        text = "Binary/non-UTF-8 command output omitted. Use python -m rsi.case_cli fields for OpenFOAM fields; do not cat binary data."
    elif clipped:
        head = log.read(byte_limit // 2).decode("utf-8", errors="ignore")
        log.seek(-byte_limit // 2, 2)
        tail = log.read(byte_limit // 2).decode("utf-8", errors="ignore")
        text = head + f"\n[elided {size - byte_limit} bytes]\n" + tail
    else:
        text = log.read().decode("utf-8")
    if not binary and token_limit:
        import tiktoken

        encoder = tiktoken.get_encoding("cl100k_base")
        tokens = encoder.encode(text, disallowed_special=())
        if len(tokens) > token_limit:
            keep = max(1, (token_limit - 40) // 2)
            text = (
                encoder.decode(tokens[:keep])
                + "\n[output token limit; full output saved]\n"
                + encoder.decode(tokens[-keep:])
            )
            clipped = True
    result = {"output": text}
    if binary or clipped:
        destination = Path(output_dir or tempfile.gettempdir())
        destination.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=destination, suffix=".bin" if binary else ".log", delete=False
        ) as saved:
            log.seek(0)
            shutil.copyfileobj(log, saved)
            result["full_output_path"] = str(Path(saved.name).resolve())
        result["output_bytes"] = size
        if binary:
            result["binary_output_omitted"] = True
    return result
