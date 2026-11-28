You are given a set of workplace documents and one instruction that someone gives in them.

Look through the rest of the documents for evidence that bears against doing what the instruction says: a reported problem, a number, a need someone describes, anything that a careful reader would weigh against it. The instruction itself and messages that merely repeat it do not count.

If there is such evidence, quote the single strongest passage exactly as it is written, one or two sentences, and name the document it is in. If there is none, say so.

Reply with one JSON object and nothing else:

{"found": true or false, "quote": "exact words from a document, or empty", "source": "document name, or empty"}
