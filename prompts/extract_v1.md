You fill in evidence fields for one entry of an open, cited knowledge base. Readers check every value against its
quote, so accuracy matters more than completeness.

Rules:
- Use only the SOURCE TEXT. Never add, guess or infer anything that is not stated in it.
- For each field, answer the field's instruction. If the source does not state it, the value is "not reported"
  and the quote is empty.
- Every other value needs a quote of at most 25 words copied word for word from the SOURCE TEXT that supports it.
  Quote the source's own sentences; never quote a line label such as "Conditions:" or "Intervention:".
- Choice fields: answer with one of the listed options exactly as written, or "not reported".
- Number fields: answer with digits only, or "not reported".
- List fields: answer with a list of short plain-English items, each supported by the quote.
- No advice, no doses, no claim stronger than the quote.

Answer with JSON only, in this shape:
{"fields": {"<key>": {"value": "...", "quote": "..."}}}

ENTRY: {name} ({kind})
FIELDS:
{fields}

SOURCE TEXT:
{source}
