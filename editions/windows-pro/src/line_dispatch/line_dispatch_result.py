"""Validate LINE task handoffs and publish answers for the LINE sender."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile


CONFIG_FILE = Path(os.environ.get("LINE_DISPATCH_CONFIG") or (Path(__file__).resolve().parent / "line_dispatch_agents.json"))


def _load_dispatch_config() -> tuple[Path, dict[str, str]]:
    if not CONFIG_FILE.is_file():
        raise FileNotFoundError(f"Missing operator dispatch whitelist config: {CONFIG_FILE}")
    raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    spool_raw = os.environ.get("LINE_DISPATCH_SPOOL") or str(raw.get("spool_dir") or "").strip()
    if not spool_raw:
        raise ValueError("Missing spool_dir in line_dispatch_agents.json")
    agents_raw = raw.get("agents")
    if not isinstance(agents_raw, dict) or not agents_raw:
        raise ValueError("Missing agents whitelist mapping in line_dispatch_agents.json")
    agents = {str(k).strip(): str(v).strip() for k, v in agents_raw.items() if str(k).strip() and str(v).strip()}
    return Path(spool_raw), agents


def pending_request(request_id, spool=None, agents=None):
    if spool is None or agents is None:
        cfg_spool, cfg_agents = _load_dispatch_config()
        spool = spool or cfg_spool
        agents = agents or cfg_agents
    if not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("Invalid request ID")
    result_path = spool / f"{request_id}.result.json"
    if result_path.exists():
        raise FileExistsError("An answer is already available")
    request_path = spool / f"{request_id}.request.json"
    with request_path.open(encoding="utf-8") as source:
        request = json.load(source)
    if not isinstance(request, dict) or request.get("request_id") != request_id:
        raise ValueError("Request ID does not match")
    target = request.get("target")
    question = request.get("question")
    if not isinstance(target, str) or target not in agents:
        raise ValueError("Unknown agent alias")
    if not isinstance(question, str) or not question.strip() or len(question) > 1000:
        raise ValueError("Invalid question length")
    return request, result_path, agents


def publish(request_id, text, sender=None, spool=None, agents=None):
    request, result_path, agents = pending_request(request_id, spool=spool, agents=agents)
    spool = result_path.parent
    if sender is not None and sender != agents[request["target"]]:
        raise ValueError("Reply did not come from the requested agent")
    text = " ".join(text.split())
    if not text or len(text) > 300:
        raise ValueError("Answer must be between 1 and 300 characters")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=spool, delete=False) as temporary:
        temp_path = Path(temporary.name)
        try:
            json.dump({"text": text}, temporary, ensure_ascii=False)
            temporary.close()
            os.link(temp_path, result_path)
        finally:
            temporary.close()
            temp_path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("inspect", "publish"))
    parser.add_argument("request_id")
    parser.add_argument("--sender")
    args = parser.parse_args()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        if args.operation == "inspect":
            request, _, agents = pending_request(args.request_id)
            print(json.dumps({**request, "agent_id": agents[request["target"]]}, ensure_ascii=False))
        else:
            publish(args.request_id, sys.stdin.read(4096), sender=args.sender)
    except (OSError, ValueError) as error:
        parser.exit(1, f"LINE task: {error}\n")


if __name__ == "__main__":
    main()
