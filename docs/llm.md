# Models: one way to name them, on every provider

Use `meydan.llm` to get the model for an agent. You name the model in a setting. Your code does not
import a provider.

Status: available. Extra: `llm`.

## Start here

```python
from meydan.llm import LLM, LLMSettings

llm = LLM(LLMSettings(thinking="high"))  # the model's name comes from MEYDAN_LLM_MODEL
agent = Agent(llm.get_model())
```

Make one `LLM` for each process. It owns the HTTP client and the limits.

## Choose a provider

| Name | Provider | It needs |
|---|---|---|
| `openrouter:deepseek/deepseek-v4.1-flash-1017` | OpenRouter | `OPENROUTER_API_KEY` |
| `vertex:gemini-3-flash-preview@global` | Gemini on Vertex AI | `MEYDAN_LLM_GCP_PROJECT` |
| `vertex-openai:deepseek-ai/deepseek-v4.1-flash-1017-maas@global` | An open model on Vertex AI | `MEYDAN_LLM_GCP_PROJECT` |

| Situation | Use | Reason |
|---|---|---|
| You try models on your computer | `openrouter:` | One key gives you all of them. |
| The app runs on Google Cloud | `vertex:` or `vertex-openai:` | There is no key to keep. |
| You test on one provider and run on another | The same dated version on both | A name without a date can be an older version. |

## Decide how much the model thinks

A model can think before it answers. The answer can be better. The person waits longer, and you pay
for the tokens.

| `thinking` | Meaning |
|---|---|
| `False` | The model does not think. |
| `"low"`, `"medium"`, `"high"`, `"max"` | The model thinks, from a little to as much as it can. |
| not set | meydan asks for nothing. The provider decides. |

| Situation | Use | Reason |
|---|---|---|
| You test on one provider and run on another | Always set it | The same model can think on one provider and not on the other. Then you test an agent that nobody talks to. |
| A person waits for each answer | Measure `False`, `"low"` and `"high"` with your scenarios | A turn can call the model more than once, and each call thinks. |
| The answer needs several steps or tools | Start with `"high"` | The model has more to decide. |
| The work is small and a person looks at it | `False` for that agent | Speed is more important. |

**Set it in your code, not in the environment.** Then your tests and your app read the same line.
`MEYDAN_LLM_THINKING` is there for a quick trial.

One agent can be different. Its own setting wins:

```python
Agent(llm.get_model(), model_settings={"thinking": False})
Editor(llm.get_model(), settings={"thinking": False})
```

The fallback models get the same setting as the first model.

### When a model does not take the setting

| Provider | What occurs |
|---|---|
| `vertex:`, `vertex-openai:` | `get_model()` raises an error. The app does not start with a setting that does nothing. |
| `openrouter:` | meydan asks only for providers that take every parameter (`require_parameters`). If there is none, OpenRouter refuses the request. |

For `vertex-openai:`, meydan has a list of the models that were seen to think
(`VERTEX_OPENAI_THINKS`). Some models accept the parameter and do not think, so an accepted request
is not a proof. If your model is not in the list, test it and open an issue.

An agent's own `model_settings` are not checked. To see if a model thought, read the reasoning
tokens of the turn ([observe](observe.md)).

Some Gemini models cannot stop. With `False` they think as little as they can.

## If you go between providers

The same model on two providers is not always the same agent. Read this before you test on one
provider and run on another, and before you change the provider of an app that people use.

Most of the differences do not raise errors. The agent answers, but it is a different agent. We met
this in a real app: its scenarios used an older version that was thinking, and people talked to a
newer version that was not.

| What can be different | Example | What meydan does | What you do |
|---|---|---|---|
| The version | A name without a date was the September version on one provider. The app ran the October version on the other. | Nothing. It uses the name that you write. | Write the dated version on both sides. |
| The default | The same version thinks by itself on one provider, and does not on the other. | `thinking` is one setting for all providers. | Always set it. Do not trust a default. |
| The name of a setting | One provider wants `reasoning: {effort}`, the other `reasoning_effort`. | It translates. | Use `thinking`, not a provider's own setting. |
| The levels | "On", `minimal` and `xhigh` become different levels. | It accepts only the levels that are the same on all. | Choose from those levels. |
| A setting that does nothing | A library drops it, or the model accepts it and ignores it. | On Vertex AI it refuses a model that was not seen to think. On OpenRouter it asks only for hosts that take every parameter. | Look at the result (the reasoning tokens), not at the accepted request. |
| How well the model keeps your output shape | The same version left out a necessary field on one provider, again and again. | It sends the output back to the model a few times. Then the turn fails, and the record says why. | Count the failed turns on each provider ([observe](observe.md)). |
| Which versions there are | A new version can be on one provider and not on the other. | It raises the provider's error. | Look before you plan to change. |
| Speed and price | The same model can be faster on one of them. | It records the time and the tokens of each turn. | Measure where the app runs. |

Do this before you change:

1. Write the version and `thinking` in one place that your tests and your app both read.
2. Run your scenarios with the provider that the app will use. If you cannot, use the same version
   and the same `thinking`.
3. Send one real request. Look at its reasoning tokens ([observe](observe.md)).

**Caution:** A fallback on another provider is also a change of provider. It occurs when you do not
look. Give it the same version if you can. meydan gives it the same `thinking`.
