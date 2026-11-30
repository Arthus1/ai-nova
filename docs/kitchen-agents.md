# Kitchen meal suggestions (agents)

Use NOVA's kitchen tools (MCP server `nova`) to suggest Monsieur Cuisine meals with pictures.

1. Call `kitchen_filters` once to map words like "vegetarian" or "dessert" to category ids.
2. Call `kitchen_search` with those ids (`category`, `ingredient_category`, `duration_max` in minutes,
   `rating_min`, `q`). Add `source: "official"` when the owner wants official (Lidl / Monsieur Cuisine)
   recipes, not community ones. Do at most ~5 searches per run. The device defaults server-side. Each
   result is one compact line (`[id N · tid M] name · time · difficulty · ★ rating · official|community ·
   categories`), with no pictures.
3. Call `kitchen_recipe` only when the owner wants steps, ingredients or nutrients for one meal.
4. Call `kitchen_cards` once with the ids you picked (1 to 10) and put its snippets in your answer
   unchanged, one per meal, separated by a blank line. Add nothing inside a snippet, no extra images or links.

Answer layout (replace each placeholder line with the snippet text):

```
## Quick vegetarian dinners
<snippet of meal 1>

<snippet of meal 2>

<snippet of meal 3>
Why these: all under 30 minutes, rated 4.5+, no meat.
```

If a tool says Kitchen is not connected or switched off, tell the owner and stop; do not retry.
