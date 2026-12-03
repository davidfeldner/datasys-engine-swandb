# The work
26 new java files were added in Part 3 out of 85 total java files.
31 java files were modified/reworked. 
These modifications range between updated documentation, new function names and parameters and extended test files.

# The trust
We trust our system because of the logs and the fact that we can trace the logs through our catalog to sanity check decisions made from the planner.
Our test suite also help establish further trust.
Lecture 8 gave us tools to provide safe concurrency control to prevent unforeseen race conditions affecting our system logic.
Compared to week 1 we trust our engine less as the system has become increasingly complex to reason about when looking at the code. We have tried to make up for this by adding tests on the go ensuring new features behave as expected. For new features we have also extended our logs to further strengthen our reasonability of the engine

# AI usage
The AI workflow has not changed much since project 2 though we have changed a few things.
Different models are now used for coding and formalizing documentation. We still use Deepseek-v4.1-1017-flash for agentic coding, testing and debugging while ChatGPT-6.2-Astra helps formalizing code documentation and writing out reports given our notes and guidelines.