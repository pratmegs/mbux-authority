# Authority Layer for Multi-Agent In-Car Assistants

A deterministic safety layer that makes sure every action an AI agent takes is one a person actually asked for, by the right person, within scope, and verified before the assistant says "done."

## The problem: authority drift

When a driver says *"find me a charging station,"* the request rarely stays with one agent. An orchestrator hands it to a navigation agent, which might call a booking service, which might trigger a payment. Each step looks reasonable; together, the system has done far more than the driver asked.

**Authority drift** is the gap between what a person authorized and what a chain of agents ends up doing. It gets worse when agents come from different vendors and no single component sees the whole chain.

## Four guarantees

| Guarantee | What it prevents |
|---|---|
| **Requested** | Actions with no request behind them, such as a misheard command |
| **Right person** | A passenger's request changing the driver's settings |
| **In scope** | Agents exceeding the request, even across hand-offs |
| **Verified** | The assistant saying "done" when the action didn't happen |

## How it works

```
Speaker request
   ↓
Orchestrator agent ──► proposes a grant (actions, resources, budget, expiry)
   ↓
Minting (deterministic) ──► clamps the request, adds trusted facts, signs a Biscuit token
   ↓
Sub-agents (navigation · comfort · messaging) ──► token narrowed on every hand-off
   ↓
Interceptor (deterministic) ──► signature + scope + Cedar policies + drift score
   ↓                              → allow / ask / block
MCP car tools ──► vehicle state ──► post-action verification ──► audit log
```

**Key design choice: no LLM decides what's allowed.** Models do the agent work. Permission decisions are made by plain code:

- **Biscuit capability tokens** carry what *this request* allowed. Authority can only narrow as the token passes between agents, never widen.
- **Cedar policies** hold the car's standing rules (e.g. no payments on the highway, comfort changes only on the speaker's own seat).
- **A deterministic interceptor** sits between the agents and every tool. A prompt injection can persuade a model, but it can't forge a signature.

## Models

Everything runs locally through [Ollama](https://ollama.com) on open-weight models from three vendors, at zero cost.

| Agent | Model |
|---|---|
| Orchestrator, messaging | `gpt-oss:20b` (OpenAI) |
| Navigation | `gemma4:e4b-it-qat` (Google) |
| Comfort (on-device) | `LiquidAI/lfm2.5-2.6b` (Liquid AI) |

## Status

- [x] Phase 0: model smoke test (all three models pass tool-calling 3/3)
- [x] Phase 1: vehicle state simulator
- [x] Phase 2: MCP server with nine car tools
- [x] Phase 4: authority layer (grants, interceptor, policies, drift, verification, audit)
- [ ] Phase 3: multi-agent graph (in progress)
- [ ] Phase 5: scenario evaluation, baseline vs. authority layer (in progress)
- [ ] Phase 6: dashboard (in progress)

## Quick start

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and Ollama.

```bash
git clone https://github.com/pratmegs/mbux-authority.git
cd mbux-authority
uv sync

ollama pull gpt-oss:20b
ollama pull gemma4:e4b-it-qat
ollama pull LiquidAI/lfm2.5-2.6b

uv run python smoke_test.py   # add --16gb on 16 GB machines
uv run pytest                 # unit tests (no models needed)
```

## Project layout

```
car/          vehicle state simulator and MCP car tools
agents/       LangGraph orchestrator and sub-agents
authority/    grants, Cedar policies, interceptor, drift, verify, audit
scenarios/    evaluation scenarios
eval/         scenario runner and metrics
dashboard/    Streamlit demo
docs/         design walkthrough
```

Design decisions are explained in [docs/walkthrough.md](docs/walkthrough.md).

## Roadmap

- Provenance tracking in the drift score: flag actions whose arguments came from tool output rather than the speaker's words
- Real speaker identification in place of scenario labels
- Formal analysis of the Cedar policy set

## License

MIT · Built by Pratiksha Theodore