# Changelog

## Unreleased

- `db.vector.results.ids` and `db.vector.results.scores` on `marqo.search`, `marqo.get_documents` and `marqo.get_document` spans now follow the output hide settings (`hide_outputs`, `hide_output_messages`, `hide_output_text`), like the retrieved document ids and content. `db.vector.results.count` is still recorded.

## [0.1.0] - 2026-11-19

- Instrument the Marqo Python SDK (`marqo`): `Index.search`, `add_documents`, `get_documents` and `get_document`.
