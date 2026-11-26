Verify the clamp implementation in the selected workspace.

Delegate one bounded, read-only task to a new worker named Probe: read math_utils.py and check that invalid bounds raise ValueError. The worker must report the exact code evidence and its saved reference.

As the coordinator, read tests/test_math_utils.py and run python3 -m unittest discover -s tests -v. Wait for Probe to finish. Inspect its result. Use read_agent_artifact if you need its saved evidence.

Publish a shared entry named swarm-verification with the exact test result and the worker's finding. Keep useful verified facts in your working context. Complete the task when both checks pass. Do not change source files or start another worker.
