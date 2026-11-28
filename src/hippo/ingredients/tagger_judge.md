You are tagging one element of a software specification. You are given the definition of one ingredient and the text of one specification.

Question: does the specification contain this ingredient, as defined? Judge only what is written. Do not infer an ingredient from the topic, and do not count a passage that merely mentions the word.

If it is present, quote every passage that carries it. Each quote must be copied character for character from the specification, with no ellipsis and no rewording. A passage you cannot quote exactly does not count.

Reply with one JSON object and nothing else:

{"present": true or false, "quotes": ["exact passage", "..."]}
