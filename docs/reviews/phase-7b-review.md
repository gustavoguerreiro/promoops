# Phase 7b review: README, demo and interview material

Date: 2026-12-14.

**How the review ran (FR-7b-5):**
- One **reviewer subagent**, fresh context, read-only, about 20 minutes.
- **Scope:** the README, the 7b spec, `docs/demo/`, the new `docs/interview/` files and the screenshot capture script.
- **What it checked against the repository:**
  - links, paths, Make targets, ports and image versions;
  - the 18 tools and their scopes, and the error codes;
  - the role-to-page table and the screenshot selectors;
  - performance figures, and the demo's freight and quote totals, recomputed from the simulator formula;
  - the separation-of-duties and reconciliation code paths.
- **Result:** the disclaimer is complete, and no document claims a GitHub CI run, a cloud deployment, a human review or a live-LLM result.
- Every finding was checked before it was fixed. **Human review:** not performed.

## Findings
| ID | Sev. | Finding | Resolution |
|---|---|---|---|
| R7B-01 | Medium | README and walkthrough said the agent gets a "single-scope" token per server; the delegated orders token also carries the draft, approval-request and execute scopes | Fixed: "one token per server, only that server's audience, only the scopes its tools need, role-gated" |
| R7B-02 | Medium | README said no tool could act on injected text; the demo script said the agent "cannot approve or execute". The agent can send an already approved order (accepted risk R7S-05) | Fixed in both, naming R7S-05 |
| R7B-03 | Medium | "Every tool call is audited" (README headline, S10, MCP Q8) repeated the over-claim corrected in R7A-09 | Fixed: audited when the call reaches the tool; refused requests are only logged (M-1) |
| R7B-04 | Medium | Security Q cited `make demo` step 14 as proof of the D-12 fix; step 14 uses a single-audience token | Fixed: cites `test_token_with_both_scopes_rejected_by_both_servers` and `test_jwt_verifier.py` |
| R7B-05 | Medium | Hands-on exercise 1 would not show anything: unit tests do not load `__main__.py`, the image needs a rebuild, and step 14 is unaffected | Rewritten: change both servers, rebuild, run the E2E test that exercises two audiences |
| R7B-06 | Low | "Three audit indexes … under 1 ms"; Q3 measured 5.0 ms | Fixed: 0.9, 0.2 and 5.0 ms |
| R7B-07 | Low | Spec said five screenshots; six are written | Fixed |
| R7B-08 | Low | Screenshot side effects understated | Fixed in the spec and the Makefile comment |
| R7B-09 | Low | Security Q listed "wrong scope" as unaudited; per-tool scope refusals are audited as `forbidden` | Fixed: only the server-wide transport 403 is unaudited |
| R7B-10 | Low | "everything shares one image" | Fixed: platform services share one image; simulators and dashboard have their own |
| R7B-11 | Low | Cited a nonexistent finding "R7A layering check" | Fixed: points to the Phase 7a review |
| R7B-12 | Low | Claimed Claude Desktop works; only MCP Inspector is documented and nothing else was tested | Fixed: Inspector documented; Claude Desktop untested |
| R7B-13 | Low | Optional separation-of-duties demo step needed a request by `olivia.ops`, which a fresh seed lacks | Fixed: the step has her draft one first |
| R7B-14 | Low | README said "each phase" was reviewed; Phase 0 (research and specs) has no review | Fixed: "each implementation phase (1–7b)" |
| R7B-15 | Low | D-32 still described the reverted `asyncio.gather` | Fixed: batched and sequential, with the R7A-05 history |

Seed alert counts were also checked: a read-only query showed 8 delayed orders against the documented 7. This is explained by earlier demo runs, and `EXPECTED_RESULTS.md` already says so.
