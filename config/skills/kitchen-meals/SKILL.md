---
name: kitchen-meals
domain: kitchen
description: Suggest Monsieur Cuisine (Lidl) meals or build a meal plan strictly from real Lidl search results using NOVA's kitchen_* tools. Use whenever the user asks what to cook, for dinner or meal ideas, a weekly meal plan, or recipes for the Monsieur Cuisine Smart; never answer those from memory.
---

# Kitchen meals: only real Lidl recipes

## When to use
- "What should I cook", "suggest dinners", "plan next week's meals", "find a recipe for ...".
- Any request that ends in NOVA's meal plan or shopping list.

## Prerequisites
- The Kitchen module is on (`nova module add kitchen`) and NOVA's MCP tools exist: `kitchen_filters`, `kitchen_search`, `kitchen_recipe`, `kitchen_cards`; for plans also `kitchen_plan_add`, `kitchen_shopping_add`, `kitchen_favorites`.
- If a tool says Kitchen is off, not logged in, or Lidl did not answer: tell the user in one line and stop. Never fall back to recipes from memory.

## Procedure
1. **Write down the constraints first** (one line, internally): diet (vegetarian, vegan, no fish, no meat), max time, difficulty, cuisine, servings, "official only", "not from favourites".
2. **Map words to filter ids once:** call `kitchen_filters` (use `group` to keep it short). Diet words map to `category` ids; main ingredient to `ingredient_category`; time to `duration_max` (minutes); "easy" to `complexity`; "well rated" to `rating_min`.
3. **Search with ALL constraints on EVERY call.** Add `q` for cuisine or ingredient words, but keep the diet category, `duration_max` and `complexity` on each search; never drop them on later searches. At most ~6 searches; prefer `limit` 6 to 10. If nothing matches, loosen ONE filter at a time and tell the user which one you loosened.
4. **Only recipes from tool results.** Every meal you propose must have an `id` that appeared in a `kitchen_search`, `kitchen_favorites` or `kitchen_recipe` result in this run. Never invent a dish, title, time or rating. If the searches found too few, say so and offer to widen a filter; do not fill the gap from memory.
5. **Verify what the filters can't.** Constraints the search can't filter (no fish, no meat, an allergy, official only) must be checked with `kitchen_recipe` for each chosen id before you include it; drop any that break a rule. Otherwise open full recipes only when needed.
6. **"Official only":** pass `source: "official"` on every `kitchen_search` when the user asks for official, Lidl or Monsieur Cuisine recipes (each result line also says `official` or `community`). For meal plans use official recipes by default. "Not from favourites": compare ids with `kitchen_favorites` and exclude matches.
7. **A week means all 7 days.** A "week's plan" covers Monday to Sunday, one dinner per day unless the user says otherwise. If fewer than 7 dishes are found, do not silently leave days empty: search for the missing days with the same filters, or ask in one line whether to fill them; always name the empty days in the answer.
8. **Plans only when asked for a plan or shopping list:** never call `kitchen_plan_add` or `kitchen_shopping_add` for a plain "suggest meals" request. **Portions are the recipe's own default** (the `Servings: N` line of `kitchen_recipe`), so the shopping list matches the recipe. Use another number only when the user names one in this request. Open each recipe with `kitchen_recipe` first, then pass that number as `servings` to BOTH `kitchen_plan_add` (its own default is 2, so always pass it) and `kitchen_shopping_add`, one recipe at a time. If a call fails, stop and report which ones were added. Say which portions you used ("recipe default" or the user's number).
9. **Answer:** search results are compact text lines without pictures. For the final answer call `kitchen_cards` once with the ids you chose (max 10) and put its snippets in your answer unchanged, one per meal, separated by a blank line. End with exactly one source line:
   `Found via Lidl search: <filters used, e.g. vegetarian, 30 min or less, easy, "curry">`

## Pitfalls
- Dropping the diet filter after the first search, then "checking by hand": slow and error-prone. Keep filters on.
- Proposing a well-known dish that never came back from the tools. That is an invented recipe.
- Using `id` instead of `tid` for `kitchen_favorite_add` (it takes the translation id).
- Long runs on a small model are slow; keep searches few and focused.

## Verification
Before answering, check: every proposed id appears in a tool result from this run; every search carried the diet, time and difficulty filters; the source line is present; for plans, each recipe was opened with `kitchen_recipe`, passes the exclusions, and the servings passed to the plan and shopping list are the recipe's own `Servings: N` unless the user named a number.
