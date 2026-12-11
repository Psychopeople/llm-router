"""Exercise ordinary and streaming chat with the official OpenAI SDK."""

import argparse

from openai import OpenAI


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--model", default="auto-router")
    args = parser.parse_args()
    messages = [{"role": "user", "content": "Reply with the word ready."}]

    with OpenAI(base_url=args.base_url, api_key="local-gateway", max_retries=0) as client:
        models = [model.id for model in client.models.list()]
        print("Models:", ", ".join(models))
        if args.model not in models:
            raise RuntimeError(f"The gateway did not advertise the requested model {args.model!r}.")
        response = client.chat.completions.with_raw_response.create(
            model=args.model, messages=messages,
        )
        print("Route:", response.headers["x-routed-profile"], response.headers["x-route-path"])
        choices = response.parse().choices
        content = choices[0].message.content if choices else None
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("The non-streaming chat completion returned no reply text.")
        print("Completion:", content)

        print("Stream:", end=" ", flush=True)
        saw_content = False
        with client.chat.completions.create(model=args.model, messages=messages, stream=True) as stream:
            for chunk in stream:
                for choice in chunk.choices:
                    if choice.delta.content:
                        saw_content = True
                        print(choice.delta.content, end="", flush=True)
                if chunk.usage is not None:
                    print(f" [usage: {chunk.usage.total_tokens} tokens]", end="")
        print()
        if not saw_content:
            raise RuntimeError("The stream ended before returning any reply text.")


if __name__ == "__main__":
    main()
