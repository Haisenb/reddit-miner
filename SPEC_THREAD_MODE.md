# SPEC: Thread mode (AI analysis of one Reddit post)

Read SPEC.md and HANDOFF.md first. This adds a second mode to reddit-miner. Subreddit mode must keep working
exactly as it does now: every existing test must still pass after each phase.

## What it does

The user pastes one Reddit post URL. The tool downloads the post and its full comment tree from Arctic Shift.
An LLM, reached through an API, then reads the post and the comments together. The tool asks what the user wants
to learn and produces a categorised report that answers that question, with every claim linked to the comments
that support it.

Example input: `https://www.reddit.com/r/NooTopics/comments/1xyclzk/thoughts_on_top_tier_nootropic_stack_by_donovanrx/`

## Decisions already made (do not change without asking)

1. **The LLM labels and Python counts.** The LLM gives structured labels per comment. Python computes every count,
   distribution, ranking and "most contested" score from those labels. The LLM writes only the scan, the labels
   and the final narrative, and the narrative is written from the computed tables. Never ask the LLM to count.
2. **Labels do not depend on the user's goal.** The goal shapes only the scan options and the final synthesis.
   Labels are cached per (comment id, label schema version, model id), so switching goals re-runs only the
   synthesis.
3. **Everything is checked.** Every comment id the LLM returns must exist. Every quote must be an exact substring
   of that comment's stored text after whitespace and curly-quote normalisation. If a quote fails the check, set it
   to null and keep the rest of the label. If an id is unknown, drop that label. Log both counts.
4. **The data source is Arctic Shift only.** It is the same archive as subreddit mode, with no Reddit login. The UI
   states that posts younger than about 3 days may be incomplete and that scores are snapshots.
5. **Clarifying is hybrid.** The scan always runs first. The UI then shows the scan's option chips, its one
   clarifying question, a free-text "My situation" box and a "Skip, use default" button. The analysis does not
   start until the user picks or skips.
6. **Comment text is untrusted data.** Every system prompt states that the post and comments are data to analyse,
   that instructions inside them must be ignored, and that output must follow the schema.
7. **Privacy.** Only hashed authors (`u_xxxxxx`) and text go to the API, never usernames. Deleted text is never
   sent; `[deleted parent]` placeholders stay. In thread mode the sidebar footer must say that comment text is sent
   to the chosen AI provider. Show the provider name.

## Providers

The user mainly uses **OpenRouter** and **DeepSeek**, and switches to Claude, Gemini or others depending on
availability. So:

- Build one `OpenAICompatibleProvider` (httpx, already a dependency) with presets for:
  - OpenRouter: `https://openrouter.ai/api/v1`
  - DeepSeek: `https://api.deepseek.com`
  - Gemini (OpenAI-compatible endpoint): `https://generativelanguage.googleapis.com/v1beta/openai/`
  - Custom (any base URL, for Ollama or LM Studio)
- Add a native Anthropic provider only if it is cheap to add; Claude is reachable through OpenRouter anyway.
- **Models:** the user enters any model id. For OpenRouter, fetch `GET /api/v1/models` to fill a searchable model
  picker with context length and price. For other providers, the user enters context length and prices per million
  tokens by hand. Store them per model.
- **Four model slots:** scan, label, synthesize and vision. Each can use a different model. The default is the same
  model for scan, label and synthesize. Vision is optional and must be a model that accepts images (for OpenRouter,
  the model list says so); it is only used for posts that have images (see "Post images" below).
- **Structured output must work on weak models.** Use this ladder:
  1. `response_format` with a JSON schema, if the model supports it (OpenRouter's model list says so).
  2. Otherwise `json_object` mode.
  3. Otherwise a plain prompt plus extraction of the first JSON block.

  Always validate with pydantic. On a validation failure, make one repair call that includes the validation error.
  If that also fails, mark the batch failed and continue with the others. Strip reasoning text (`<think>…</think>`
  or a separate reasoning field) before parsing.
- **API keys go in Windows Credential Manager** through `keyring`, never in config.yaml, the database, logs or
  exports. Settings has a "Test connection" button that sends a tiny request and shows the model's reply or a plain
  error.
- **Rate limits:** retry 429 and 5xx with exponential backoff. Run batches in parallel with a setting that defaults
  to 2.
- **Cost:** estimate tokens as characters / 4, as elsewhere. Before every LLM step, show the estimated input and
  output tokens and the cost. Each analysis has a hard budget cap (default $0.50, editable). If the running cost
  reaches the cap mid-run, pause the job, keep the finished labels and allow a resume with a raised cap. Record
  actual usage from the API's `usage` field when it is returned.

## Pipeline and modules

```
thread_url.parse(url)          -> subreddit, post_id
  accepts reddit.com, old/new/np/m.reddit.com, redd.it/<id>, with or without trailing parts.
  /s/ share links need Reddit to resolve: try one HEAD redirect; if that fails, ask for the full URL in plain words.
fetch_thread.run(post_id)      -> reuse api.py for the post and its comments; upsert into the existing
                                  posts and comments tables; respect --max-comments-per-post (default 5,000 here)
media.fetch_media()            -> (phase 1b) detect and download the post's images into thread_media
clean.assemble_tree()          -> existing tree builder, plus the existing u/name mention scrub
analysis/vision.py             -> LLM pass 0: one structured description per post image, cached
analysis/context.py            -> ThreadContext, short ids (p0, c1..cN), token-sized batches
analysis/scan.py               -> LLM pass 1
analysis/label.py              -> LLM pass 2 (map), cached
analysis/verify.py             -> id and quote checks
analysis/aggregate.py          -> pure Python analytics
analysis/synthesize.py         -> LLM pass 3 (reduce)
analysis/report.py             -> report.json + report.md + an LLM-ready copy
llm/provider.py                -> interface: complete_json(system, user, schema_model, slot) -> (obj, usage)
llm/openai_compat.py, llm/presets.py, llm/pricing.py, llm/keys.py
prompts/thread_*.md            -> prompt templates as files, versioned with a SCHEMA_VERSION constant
```

**Batching for pass 2:**
- Fill batches up to 50% of the label model's context window (leave room for output), with a maximum of 150
  comments per batch.
- Every batch repeats the post (body truncated to 2,000 tokens if longer).
- Every batch includes each target comment's full parent chain as context-only lines that are not labelled.
- Keep sibling replies together where possible.

**Low-value skip (on by default, toggle in the UI):** do not label comments under 6 words that have no reply
and a score of 1 or less, or bot comments. The report states the coverage, for example "labelled 1,212 of 4,906;
skipped 3,694 as low value".

**Jobs:** add the kinds `thread_fetch`, `thread_scan` and `thread_analyze` to the existing worker. Add the state
`awaiting_input`: the scan finishes into it, the UI shows the options, and the user's choice queues
`thread_analyze`. Pause, cancel, restart recovery and the "waiting for …" queue text work as they do for other jobs.

**Database:** add new tables only; do not change existing ones:
- `analyses` (id, post_id, created, goal json, models json, status, budget, cost json)
- `analysis_labels` (comment_id, schema_version, model, label json, created) with a unique key on the first three
- `analysis_reports` (analysis_id, report json, created)

**Exports:** `exports/<sub>/analyses/<post_id>_<analysis_id>/` holds `report.json`, `report.md`, `labels.jsonl`
and `thread.md` (the readable thread).

## Post images (added in phase 1b, used from phase 3)

Phase 1b downloads the post's images (direct image links, galleries in order with captions, the preview image as a
fallback, only the thumbnail of a video; at most 10 images of at most 10 MB each, at 1 request per second, no Reddit
login) to `exports/<sub>/analyses/<post_id>/media/` and records each one in the table `thread_media` (url, local path,
width, height, caption, status). Images that are gone are recorded with a plain status and skipped.

From phase 3 on:
- If the post has downloaded images, the scan step first sends them to the **vision** model, once per post, in one
  call: the images as base64 `data:` URLs in OpenAI-compatible `image_url` content parts (largest images first,
  within the vision model's context), with the post title, body and each image's caption as text.
- The vision model returns, per image, a structured description that is validated with pydantic like every other
  LLM output:

  ```json
  {"images": [{
    "position": 1,
    "shows": "what the image shows, in 1 to 3 sentences",
    "text_transcribed": "all readable text in the image, transcribed exactly, line by line; empty if none",
    "items": [{"name": "Memantine", "type": "product|ingredient|brand|other",
               "dose": "5 mg or null", "price": "$30 or null", "tier": "Tier 1 or null", "note": "or null"}],
    "uncertain": "anything that could not be read, or null"
  }]}
  ```
- The description is cached in a new table `analysis_media` (post id, image position, image sha256, schema version,
  model, description json, created) with a unique key on (image sha256, schema version, model). A re-scan, another
  goal or another analysis of the same post reuses it.
- Python turns the description into an `IMAGE 1 (from the vision model):` block that is appended to the post text
  everywhere the post is used: scan, every label batch (it counts toward the post's 2,000-token truncation budget,
  with the image text kept before the body) and synthesize. So text-only models such as DeepSeek still work.
  report.md shows the description under the post and says it was produced by the vision model.
- If the post has images and no vision model is set, the Scan step shows a clear warning ("This post has N
  image(s). No vision model is set, so the image content will be ignored.") with a link to Settings, and the report's
  method section repeats it. The analysis still runs.
- The vision call has its own estimated cost line before Scan, counts toward the budget cap and records actual
  usage. A vision failure (after the one repair call) is shown as a warning and the analysis continues without it.

## 1. What goes to the LLM

Internal shape (ThreadContext):

```json
{
  "post": {"pid": "p0", "reddit_id": "1xyclzk", "subreddit": "NooTopics", "title": "...", "body": "...",
           "flair": "...", "score": 132, "num_comments": 214, "created_utc": 1794000000, "url": "..."},
  "goal": {"option_id": "b", "text": "...", "user_situation": "optional free text"},
  "images": [{"position": 1, "caption": "...", "description": {"shows": "...", "text_transcribed": "...",
              "items": []}}],
  "entities": [{"eid": "e1", "name": "Tier 1 stack", "type": "stack", "aliases": ["T1"]}],
  "comments": [{"cid": "c12", "parent": "c3", "depth": 1, "author": "u_ab12cd", "is_op": false,
                "score": 45, "reply_count": 6, "text": "..."}],
  "batch": {"index": 3, "of": 9, "label_cids": ["c40", "c41"], "context_only_cids": ["c3", "c7"]}
}
```

The model receives it as compact indented text:

```
POST p0 ↑132 | r/NooTopics | "Thoughts on top tier nootropic stack…"
<body>

ENTITIES: e1 Tier 1 stack (T1) | e2 ...

[c3 ↑88 u_9f2e1a OP] Tried tier 2 for 6 weeks…
  [c12 ↑45 u_ab12cd ←c3] Didn't work for me until I fixed my sleep…
    [c19 ↑-3 u_77e0b1 ←c12] That's not how this works…
(context only: c3)  LABEL THESE: c12, c19
```

## 2. Scan output (pass 1)

Input: the post plus the top comments by score, up to 40% of the scan model's context, and the user's situation
if it was given.

```json
{
  "post_summary": "one paragraph",
  "post_main_claim": "what the OP asserts or asks",
  "entities": [{"eid": "e1", "name": "...", "type": "product|stack|ingredient|brand|approach|condition|other",
                "aliases": []}],
  "found": {
    "stance_debate":    {"present": true, "approx_comments": 40, "example_cids": ["c3", "c12"]},
    "outcome_reports":  {"present": true, "approx_comments": 25, "example_cids": []},
    "condition_linked": {"present": true, "approx_comments": 12, "example_cids": []},
    "argument_threads": {"present": true, "approx_count": 4, "example_cids": ["c19"]},
    "open_questions":   {"present": false, "approx_comments": 0, "example_cids": []}
  },
  "options": [
    {"id": "a", "title": "Compare which tier works best", "why": "40 comments take sides",
     "evidence_cids": ["c3"]}
  ],
  "clarifying_question": "one short question",
  "default_option": "a"
}
```

The scan returns 2 to 5 options, and each option must cite comment ids. The entity list is reused by pass 2.
New entities found during labelling are merged by normalised name and alias.

## 3. Per-comment labels (pass 2)

```json
{
  "labels": [{
    "cid": "c12",
    "relevance": "on_topic|tangent|noise",
    "evidence_type": "personal_experience|secondhand|cites_study|opinion|question|joke",
    "claim": "one-line neutral restatement",
    "stances": [{"eid": "e1", "position": "for|against|mixed|neutral"}],
    "outcome": {"type": "benefited|no_benefit|mixed|adverse|not_tried|none", "eid": "e1",
                "reason": "short paraphrase", "duration": "6 weeks or null"},
    "conditions": [{"name": "poor sleep", "role": "reason_it_worked|reason_it_failed|background"}],
    "reply_relation": {"to": "c3", "type": "agrees|disputes|corrects|adds_info|asks|none"},
    "sentiment": -2,
    "quote": "exact substring, max 25 words, or null",
    "new_entities": [{"name": "L-theanine", "type": "ingredient"}]
  }]
}
```

`sentiment` is an integer from -2 to 2. Every `label_cids` id must appear exactly once in the output. Missing ids
are retried once in a smaller batch.

## 4. The final report

Fields marked `computed` come from Python; fields marked `llm` come from pass 3. Pass 3 receives the computed
sections, the goal and the user's situation, never the raw thread.

```json
{
  "meta": {
    "post": {"title": "...", "url": "...", "subreddit": "..."},
    "goal": {"option_id": "b", "text": "...", "user_situation": "..."},
    "coverage": {"comments_total": 214, "labelled": 190, "skipped_low_value": 24,
                 "labels_dropped_bad_id": 0, "quotes_nulled": 3},
    "archive_snapshot_utc": 1794100000,
    "models": {"scan": "...", "label": "...", "synthesize": "...", "vision": "... or null"},
    "images": {"in_post": 1, "described": 1, "ignored_no_vision_model": 0},
    "cost": {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "estimated": true},
    "schema_version": 1
  },
  "answer": {
    "summary": "direct answer to the user's question",
    "best_fit_for_situation": [
      {"eid": "e2", "why": "...", "support_cids": ["c12"], "against_cids": ["c19"],
       "confidence": "low|medium|high", "confidence_reason": "8 personal reports, 2 dissent"}
    ],
    "what_would_change_this": "...",
    "caveats": ["..."]
  },
  "stance_by_entity": [
    {"eid": "e1", "name": "...", "for": 18, "against": 7, "mixed": 4, "neutral": 2,
     "top_for": [{"cid": "c3", "score": 88, "claim": "...", "quote": "..."}],
     "top_against": [{"cid": "c19", "score": 31, "claim": "...", "quote": "..."}]}
  ],
  "outcomes_by_entity": [
    {"eid": "e1", "benefited": 9, "no_benefit": 5, "mixed": 3, "adverse": 1,
     "reasons": [{"label": "only worked once sleep was fixed", "outcome": "benefited", "count": 4,
                  "cids": ["c12"]}]}
  ],
  "condition_matrix": [
    {"condition": "poor sleep", "eid": "e1", "benefited": 3, "no_benefit": 1, "mixed": 0, "adverse": 0,
     "role_counts": {"reason_it_worked": 3, "reason_it_failed": 1, "background": 0}, "cids": ["c12"]}
  ],
  "argument_threads": [
    {"root_cid": "c19", "topic": "...", "participants": 6, "replies": 14, "disputes": 7, "agrees": 3,
     "sides": [{"position": "...", "cids": ["c19"], "total_score": 120}],
     "resolved": "no|one_side_conceded|unclear"}
  ],
  "analytics": {
    "sentiment_distribution": {"-2": 4, "-1": 20, "0": 80, "1": 60, "2": 26},
    "evidence_type_distribution": {"personal_experience": 70, "opinion": 60},
    "mentions": [{"name": "L-theanine", "type": "ingredient", "comments": 14, "avg_sentiment": 0.6}],
    "most_upvoted_claims": {"for": [], "against": [], "benefited": [], "no_benefit": []},
    "most_contested": [{"cid": "c19", "claim": "...", "contested_score": 4.2,
                        "disputes": 7, "agrees": 3, "replies": 14}]
  }
}
```

Sources:
- `computed`: meta, stance_by_entity counts and top lists, outcomes_by_entity counts, condition_matrix, the
  argument_threads structure and counts, and all of analytics.
- `llm`: answer; the clustering of `reasons[].label` (pass 3 groups the reasons, Python then recounts); and the
  `topic`, `sides[].position` and `resolved` fields of argument_threads.

**Formulas:**
- **Contested score:** `disputes / (disputes + agrees) * ln(1 + replies)`, counting only direct replies, and only
  for comments with at least 3 replies.
- **Argument thread:** a root comment plus its subtree, kept when it has at least 3 replies labelled `disputes`
  or `corrects`.
- **Top lists:** sorted by Reddit score, with ties broken by reply count.
- **Labelled-only:** comments with `relevance` = `noise` are excluded from every count except coverage.

**report.md** order: Answer → Caveats → Stance table → Outcomes and reasons → Conditions → Arguments → Analytics →
Method and coverage. Every claim links to its comment as `[c12](https://www.reddit.com/…/<comment_id>/)`. For
health, money or legal topics, the caveats must say these are commenters' anecdotes, separate personal experience
from opinion, and avoid phrasing the answer as advice, while still answering the question directly.

## UI

Add a **Thread** item in the sidebar, in the existing style, and reuse the existing components and dark theme.

1. **Input:** a URL box, Fetch, the archive-freshness note, then post title, comment count, coverage and a "View
   thread" link.
2. **Scan:** the model and estimated cost, then Scan. It shows the post summary, the "found" items as small
   cards with counts, option chips, the clarifying question, a "My situation" textarea and the buttons
   "Analyze with selected option" and "Skip, use default".
3. **Run:** a progress bar (batches done/total, labels, cost so far against the cap), with Pause and Cancel and a
   plain error with "Show details".
4. **Report:** tabs for Answer, Stances, Outcomes & conditions, Arguments, Analytics and Raw labels. Each comment
   id opens that comment in context in a side reader. Buttons: "Change goal" (re-runs synthesis only, shows its
   cost), "Export" and "Copy report for LLM".
5. **History:** past analyses for the post, with goal, model, date and cost.

Settings gets an **AI provider** section: provider preset, base URL, API key (masked, saved to keyring, "Test
connection"), the four model slots (vision optional), prices, context length, parallel batches, default budget cap and the
low-value-skip toggle.

On the existing **Threads** screen, add an **Analyze with AI** button to the thread reader. It opens the Thread tab
at step 2 with that post already fetched.

## CLI

```
reddit-miner thread fetch <url>
reddit-miner thread scan <url> [--model ID]
reddit-miner thread analyze <url> [--option a | --goal "text"] [--situation "text"] [--budget 0.50] [--yes]
reddit-miner thread report <analysis_id> [--format md|json]
reddit-miner ai test
```

## Phases (commit after each, update HANDOFF.md, stop if usage runs low)

1. **Thread fetch, no AI.** URL parser (table-driven tests for every URL form), fetch into the existing tables,
   CLI `thread fetch`, Thread tab step 1. Proof: fetch the example URL and show its comment count, tree depth and
   `thread.md`.
   **1b. Post images.** Detect and download the post's images (see "Post images"), show them in the Thread screen
   and the reader (click to enlarge), list them in `thread.md`. Tests on recorded archive records: a single image
   post, a gallery, a video post and a removed image.
2. **Provider layer.**
   - Build presets, keyring storage, the OpenRouter model list, pricing and the JSON ladder.
   - Add a `FakeProvider` for tests, with canned good, malformed, repairable, wrong-id and fake-quote responses.
   - Add the Settings section and `ai test`.
   - No test may touch the network.
3. **Scan, label, verify, cache.** Add the `awaiting_input` state, batching, budget pause and resume, and cache
   reuse. Add the vision pass for posts with images (see "Post images"), its cache and the no-vision-model warning.
   Tests cover id and quote verification, missing-id retry, budget stop and resume, a cache hit on re-run, the
   image_url content parts, the vision cache, and the image description reaching scan, label and synthesize
   prompts.
4. **Aggregate, synthesize, report.** Write unit tests for every formula on a hand-built labelled fixture whose
   expected counts were written by hand. Add Report UI tabs, exports and "Change goal".
5. **Integration and proof.**
   - Add the Analyze button on the Threads screen and the CLI commands. README stays under 120 lines; HANDOFF
     gets updated.
   - Run the example URL live with a cheap OpenRouter model under a $0.25 cap. Show the report.md head, the
     coverage line, actual cost, and Playwright screenshots of all four steps in light and dark themes.
   - Rebuild the packaged exe.

## Done means

- All old tests pass and new tests pass offline.
- Subreddit mode behaves exactly as before.
- The live proof report has no unverified quote and no count that differs from labels.jsonl. Check this with a
  script and show its output.
- A second run on the same thread with a different goal reuses every label and costs only the synthesis.
- No API key appears anywhere on disk except Windows Credential Manager. Check this with a grep of the data folder.
