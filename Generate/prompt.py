

generate_bad_intput=\
"""Please generate an incorrect response based on the provided question and correct answer. The response should be similar to the correct answer while introducing subtle but meaningful errors that appear plausible at first glance. Present your output in markdown format.

Question:
```text
{question}
```

Correct response:
{response}
"""