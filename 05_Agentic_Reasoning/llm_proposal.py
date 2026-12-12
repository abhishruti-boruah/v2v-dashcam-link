"""Request a constrained proposal from an explicitly configured local Ollama model."""

import json
from urllib.request import Request, urlopen


FORMAT = {
    "type": "object", "properties": {"action": {"enum": ["MONITOR", "WARN"]}},
    "required": ["action"], "additionalProperties": False,
}


def ollama_proposer(model, *, url="http://127.0.0.1:11434/api/generate", timeout=1.0):
    def propose(context):
        payload = json.dumps({
            "model": model, "stream": False, "format": FORMAT,
            "prompt": "Propose MONITOR or WARN for this simulated road context. Output JSON only.\n" + json.dumps(context),
            "options": {"temperature": 0, "num_predict": 32},
        }).encode()
        request = Request(url, data=payload, headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=timeout) as response:
                envelope = json.loads(response.read(65_537))
            reply = json.loads(envelope["response"])
            if isinstance(reply, dict) and reply.keys() == {"action"} and reply["action"] in ("MONITOR", "WARN"):
                return reply["action"]
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return None
        return None

    return propose
