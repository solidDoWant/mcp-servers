# mcmaster changelog

## 0.1.1

- Fix a `filters` value with a unit (such as `10 mm`) matching nothing once the table was narrowed.
- Fix a size also matching its decimal sizes (`M3` matching `M3.5`).
- Tell the model to put sizes in `filters` rather than in the query.

## 0.1.0

First release: `search` and `get_filters`, over frk2/mcmaster-cli.
