# Changelog

## Unreleased

- `elasticsearch.document_id` on `index` and `delete` spans now follows the input hide settings (`hide_inputs`, `hide_input_messages`, `hide_input_text`, `hide_input_images`), the same settings that cover the indexed document body; it is no longer recorded while any of them is on.
- The `routing` and `preference` request parameters of `search`, `index` and `delete` follow the same input hide settings and are left out of `gen_ai.request.parameters` while any of them is on; the other request parameters (`size`, `refresh` and so on) are still recorded.
- Result ids, scores and top score follow the output hide settings; numpy and other array-likes are omitted as vectors; values of unknown types are recorded as a type note; numeric and boolean values deep in a request are kept; the deprecated `body=` forms of `index`, `bulk` and `search` are read as input content, write counts and request parameters; `retriever` searches record their query and top-k.

## 0.1.0

- Initial release: RETRIEVER spans for `search` and `knn_search`, VECTOR_DB spans for `index`, `bulk` and `delete`, for `Elasticsearch` and `AsyncElasticsearch` (elasticsearch-py 8.x and 9.x). Content follows the traceAI `TraceConfig` hide settings; vectors and raw bodies are never recorded.
