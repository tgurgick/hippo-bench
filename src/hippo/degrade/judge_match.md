You are given a numbered list of statements that a reader took from some documents, and a list of requirements. You are not given the documents.

For each requirement, decide whether the statements cover it: would someone who had only the statements know to build what the requirement describes? The wording may differ. A requirement that names an exact literal (a message, a code, a column name) is covered only if the statements give that literal or one that follows directly from them. If only part of a requirement is covered, answer false.

Reply with one JSON object and nothing else, with one entry per requirement id:

{"covered": {"<requirement id>": true or false}}
