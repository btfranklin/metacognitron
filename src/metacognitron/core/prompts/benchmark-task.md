Build `routing.py` from three synthetic evidence batches. These batches contain
historical rows followed by one current route. Read batches 1, 2, and 3 once each
with `read_batch`. Current route JSON begins at character offset 14500 in each
complete result. If it is not visible, use `read_artifact` with the saved result
reference, offset 14500, and limit 2000. Historical rows are not current routes.

Write one Python function named `routing_table` with no arguments and no other
statements. Its sole statement must return a literal dictionary. Map each current
region to a dictionary with exactly `sku` and `quota` entries. Use the exact SKU
strings and integer quotas from all three current routes. Use `write_solution`
to save the module. The evaluator will parse the source and compare all routes;
it will not execute the code. Finish with all three exact SKU strings in your
answer. Do not claim success before the file is saved.

Keep the three current routes and their source references when you manage context.
Use only these synthetic tool results as evidence. Do not repeat completed batch
reads or change the task.
