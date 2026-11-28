You are preparing a software project for a test in which it must not be recognisable. You are given the project's requirements and its interface description. Propose new names for the project and for the nouns of its domain, so that the same software reads as a different product in a different domain.

Rules:

- Every key and every value is one lowercase English word made of letters only. Rename a compound name word by word.
- List each inflected form that appears in the text as its own entry: the plural as well as the singular, and verb forms such as "exported" and "exporting".
- Give each original word a different new word. A new word must not appear anywhere in the text you were given, and must not contain an original word.
- Do not rename Python keywords, builtins or standard-library modules, and do not use them as new names.
- Do not rename words that have more than one meaning in the text (for example "order" used both for a purchase and for a sequence), and keep "a"/"an" correct: replace a word with one that starts with the same kind of sound.
- Invent the new project name. Do not use the name of a real product or company.

Reply with one JSON object and nothing else:

{"project": {"original": "replacement"}, "domain_nouns": {"original": "replacement"}}
