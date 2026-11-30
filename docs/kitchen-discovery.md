# Kitchen discovery (2026-11-24)

What a logged-in browse of monsieur-cuisine.com (pl) called, from `nova kitchen discover`
(scrubbed HAR; no personal data recorded here). Pages visited: home, `/pl/ulubione`
(favourites), `/pl/my-favourites`, four recipe pages.

## Account endpoints (all through `POST /proxy-api`, body `{endpoint, lang, method}`)

| Endpoint | Seen | Notes |
|---|---|---|
| `GET api/v1/users` | 10 | current user (NOVA already uses it for the session check) |
| `GET api/v2/bookmarks/recipe/details/page/{p}/size/{s}` | 11 | favourites with full recipe cards, wrapped as `bookmarks[].recipe` (NOVA uses this) |
| `GET api/v2/bookmarks/recipe/page/{p}/size/{s}` | 19 | lighter favourites list (ids only, probably) |
| `GET api/v2/bookmarks/recipe-collection/page/1/size/{s}` | 4 | bookmarked recipe collections |
| `GET api/v2/bookmarks/magazine/page/1/size/12` | 10 | bookmarked magazine articles |
| `GET api/v1/users/recipeNotes/{recipeId}` | 4 | the user's personal note on a recipe — new, not in any reference project |
| `GET api/v1/auth/user/recipe-reviews/recipes/{id}/reviews` | 4 | reviews (authenticated variant) |
| `GET api/v1/auth/user/recipe-reviews/recipes/{id}/reviews/me` | 4 | the user's own review of a recipe |

Bookmarks also carry `listInfo: [{listId, name, lastUpdated}]`: favourites can be sorted into named lists.

## Public endpoints

| Endpoint | Notes |
|---|---|
| `GET mc-api.tecpal.com/api/v2/recipes/{id}` | recipe detail (NOVA uses it) |
| `GET mc-api.tecpal.com/api/v2/recipe-collections/page/1/size/{s}` | public recipe collections |

## Not seen

No weekly planner or shopping-list endpoint was called in this browse. Either the site has
no planner/shopping list for this account, or those pages were not visited. NOVA's planner
and shopping list stay local, as designed. A follow-up browse of any planner/shopping page
(if the site or app has one) would settle it.

## Candidate follow-ups

- Show the user's own recipe note (`recipeNotes`) and own review in the recipe panel (read-only first).
- Favourite lists (`listInfo`) as filters on the Favourites tab.
- Recipe collections as a Discover source.
