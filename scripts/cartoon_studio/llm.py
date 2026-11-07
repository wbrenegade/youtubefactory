"""Language-model access for the showrunner (FaceFree build).

The original app called Ollama or the Claude API itself. In FaceFree every model call goes through the platform's metered client
(phase3 LLMClient: spend ledger, per-run budget, outbound guard), plugged in as BACKEND for the duration of one episode job.
With no BACKEND the showrunner uses its offline designer/writer.

BACKEND(system, prompt, max_tokens) -> str (the model's text). Every call here returns a parsed JSON object or raises LLMError.
"""
import json
import re
import threading

BACKEND = None
_lock = threading.Lock()


class LLMError(RuntimeError):
    pass


def extract_json(text):
    """Pull the first JSON object out of model text (tolerates code fences and chatter)."""
    if not isinstance(text, str):
        raise LLMError('Model returned no text')
    text = text.strip()
    fence = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    start = text.find('{')
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == '\\':
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(text[start:i + 1])
                        if isinstance(value, dict):
                            return value
                    except ValueError:
                        break
                    break
        start = text.find('{', start + 1)
    raise LLMError('Model did not return valid JSON')


def complete_json(system, prompt, max_tokens=4000, retries=1, settings=None):
    """Ask the plugged-in model for JSON. Retries once, feeding back the parse error. Offline (no BACKEND) -> LLMError."""
    call = BACKEND
    if call is None:
        raise LLMError('Offline mode')
    system = system + '\nRespond with a single JSON object only. No markdown, no commentary.'
    last = None
    for attempt in range(retries + 1):
        p = prompt if attempt == 0 else (prompt + f'\n\nYour previous answer was rejected ({last}). '
                                         'Return ONLY one valid JSON object that follows the schema exactly.')
        try:
            return extract_json(call(system, p, max_tokens))
        except LLMError as ex:
            last = str(ex)
        except Exception as ex:  # budget refusals, provider errors: the showrunner falls back to its offline writer
            raise LLMError(f'{type(ex).__name__}: {str(ex)[:200]}') from None
    raise LLMError(last or 'Unknown model error')
