# Update recipe rows in place

Tandoor keeps steps and ingredients as rows. The connector used to send an updated recipe without row ids, so Tandoor
replaced every row, and every unmanaged field (attached file, hidden ingredients table, import text) was lost with it,
even when only the servings changed. An update now pairs the steps and ingredients of the draft with the rows Tandoor
has: steps once per plan, ingredients again after the decisions, which can change the food a name means. Both the
changes shown and the payload follow from that pairing (`pairing.py`). A paired row is sent with its id and only the
fields that differ; everything else is left out, and Tandoor keeps it. Only ids read from this very recipe are sent,
because Tandoor would share a row of another recipe between both.

Tandoor does not make this safe by itself: a PATCH is not a transaction, and unknown ids are skipped without an error.
Therefore the recipe is read again directly before the PATCH, new rows are always complete, and the answer is compared
with what was intended; a difference is a warning that names the snapshot. An ingredient moved to another step becomes
a new row there and is shown as removed and added. Keeping its row would only save the import text, and would make the
pairing span steps. A restore pairs in the same way, against the rows the recipe has now, and sends the unmanaged
fields of the snapshot where they differ. `tests/integration/test_tandoor_facts.py` pins the behaviour of Tandoor this
relies on.
