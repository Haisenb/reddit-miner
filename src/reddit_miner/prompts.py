"""research_pack/PROMPTS.md: ready-to-paste prompts for the five research lenses."""

_RULES = """Rules for this analysis:
- Use only the threads I pasted or uploaded. Do not use outside knowledge about this market.
- Cite the thread URL for every claim. A claim without a URL does not count.
- If the threads do not support an answer, write "not enough evidence" instead of guessing.
- Quote people exactly and keep quotes short (one or two sentences).
- Scores and matched signals in the files come from simple phrase matching. Treat them as a
  rough filter, not as findings.
- Authors are anonymised (u_xxxxxx). `[deleted parent]` marks a removed comment that was kept
  only so the replies make sense."""

TEMPLATE = """# Research prompts for r/{sub}

How to use: upload or paste one or more files from `chunks/` (or `threads.jsonl`) into your
LLM, then paste one of the prompts below. Run a prompt once per chunk, then ask the LLM to
merge its answers across chunks and re-count.

**Which lens first?** For a market that is new to you, start with lens 1 (pain) and lens 2
(workarounds and competitor failures). They tell you whether there is a real, repeated problem.
Run lenses 3 and 4 next to learn the language and the money involved. Run lens 5 last, once
the first four have evidence behind them.

---

## Lens 1: Pain and recurring frustrations

```
You are analysing Reddit threads from r/{sub} to find recurring pain points.

Task: cluster what is broken, frustrating or missing for these people.
For each theme give:
1. A short name for the theme and a one-sentence description.
2. A count: in how many distinct threads the theme appears (list the thread URLs).
3. Two or three short exact quotes, each with its thread URL.
4. Who is affected (role or situation, only as described in the threads) and how severe it
   sounds (mild annoyance, recurring cost, or blocking problem), with the evidence for that.
Sort themes by thread count, highest first. End with a list of themes you saw only once.

{rules}
```

## Lens 2: Workarounds, habits and competitor failures

```
You are analysing Reddit threads from r/{sub} to learn how people cope today.

Task, in two parts:
A. Workarounds and habits: list every way people currently solve or avoid their problems
   (spreadsheets, manual routines, hiring someone, a combination of tools, doing nothing).
   For each: what they do, what it costs them in time, money or effort, a count of threads,
   and thread URLs.
B. Existing tools, products and brands: list each one that is mentioned. For each: what people
   like, what they dislike and why, whether anyone says they left it or are looking to
   replace it, a count of threads, and thread URLs with short quotes.
Finish with the three biggest gaps between what people need and what the existing options
deliver, each backed by URLs.

{rules}
```

## Lens 3: Psychological and emotional profile of the community

```
You are analysing Reddit threads from r/{sub} to understand the community's mindset and
language, for use in copywriting and positioning.

Task: describe, for the community as a whole:
1. Fears and worries.
2. Status wishes: what they want to be, have, or be seen as.
3. Limiting beliefs: things they assume are impossible, too hard, or "just how it is".
4. Exact language: recurring phrases, slang, abbreviations and metaphors, quoted word for word.

Every claim needs at least 2 short quoted examples with thread URLs, and a count of how many
threads show it. Use two clearly separated sections for each point: "What people said"
(quotes and counts only) and "What I infer" (your interpretation, labelled as inference).
Describe the community in aggregate only. Never profile, single out or speculate about an
individual user, and do not link several comments to the same person.

{rules}
```

## Lens 4: Willingness to pay and pricing anchors

```
You are analysing Reddit threads from r/{sub} to find evidence about money.

Task: list every mention of money, budgets, prices, subscriptions, fees, or time wasted
(hours per week, days lost). For each mention give: the exact quote, the amount and what it
was for, whether the person found it cheap, fair or too expensive, and the exact thread URL.
Then summarise:
1. Price points people already pay, grouped by what they pay for, with counts.
2. Prices people called too expensive, and prices they called worth it.
3. Time costs people describe, converted to hours per month where the thread allows it.
4. Any explicit statement of willingness to pay for something that does not exist yet.
Do not estimate a price that nobody stated.

{rules}
```

## Lens 5: Opportunity matrix

```
You are analysing Reddit threads from r/{sub} to propose business opportunities that are
strictly grounded in the evidence.

Task: propose exactly three ideas, no more and no fewer:
1. Exactly one micro-SaaS or automation idea.
2. Exactly one information product, content or community idea.
3. Exactly one service, agency or e-commerce idea.
For each idea give: the specific pain it addresses, the thread citations that support it
(URLs with short quotes, and a count of supporting threads), who would pay and what evidence
there is that they would, what people use today instead, and the main risk for this idea.
If the threads do not support an idea in one of the three categories, say "not enough
evidence" for that category instead of inventing one.

{rules}
```
"""


def render_prompts(sub: str) -> str:
    return TEMPLATE.format(sub=sub, rules=_RULES)


def prompt_lenses(sub: str) -> list[dict]:
    """The five lenses of PROMPTS.md as [{id, title, prompt}], for copy-to-clipboard."""
    import re
    text = render_prompts(sub)
    found = re.findall(r"^## Lens (\d): (.+?)\n+```\n(.*?)\n```", text, re.MULTILINE | re.DOTALL)
    return [{"id": int(n), "title": title.strip(), "prompt": body.strip()}
            for n, title, body in found]
