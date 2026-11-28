You are given a set of workplace documents about a piece of software a team is about to build. You have nothing else: no code, no tests, no other background.

List every requirement the documents state or clearly imply about what the software must do. Include behaviour, inputs and outputs, error handling, data formats and constraints. Include requirements that are buried in chatter or scattered across documents. Write each one as a single self-contained sentence, keeping exact literals (command names, messages, codes, column names) as the documents give them.

Do not add anything the documents do not support, and do not fill gaps with what software like this usually does.

Reply with one JSON object and nothing else:

{"statements": [{"text": "one requirement", "source": "the document it comes from"}]}
