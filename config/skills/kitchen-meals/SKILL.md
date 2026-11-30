---
name: kitchen-meals
domain: kitchen
description: Suggest Monsieur Cuisine meals with pictures using NOVA's kitchen tools (kitchen_filters, kitchen_search, kitchen_recipe). Use when the owner asks what to cook, for recipe ideas or a Monsieur Cuisine recipe.
---

1. Call `kitchen_filters` once to map words like "vegetarian" or "dessert" to category ids.
2. Call `kitchen_search` with those ids (`category`, `ingredient_category`, `duration_max` in minutes,
   `rating_min`, `q`). Do at most ~5 searches per run. The device defaults server-side.
3. Call `kitchen_recipe` only when the owner wants steps, ingredients or nutrients for one meal.
4. Put one snippet per meal in your answer, copied unchanged from the search result (not the `[id]` line),
   separated by a blank line. Add nothing inside a snippet, no extra images or links.

Answer layout (replace each placeholder line with the snippet text):

```
## Quick vegetarian dinners
<snippet of meal 1>

<snippet of meal 2>

<snippet of meal 3>
Why these: all under 30 minutes, rated 4.5+, no meat.
```

If a tool says Kitchen is not connected or switched off, tell the owner and stop; do not retry.
