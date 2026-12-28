# tandoor-mcp

A connector that lets Claude plan recipes with one cook and save them into that cook's Tandoor. These are the words
the code, tests and docs use for it.

## Language

### Recipes

**Base recipe**:
A recipe that serves as a building block for others, marked as such by a keyword. It never contains another base recipe.
_Avoid_: Component, sub-recipe

**Combination**:
A recipe that contains one or more copies of base recipes, plus whatever only it needs.
_Avoid_: Composite, parent recipe

**Factor**:
How many times a base recipe goes into a combination.
_Avoid_: Multiplier, scale

**Copy**:
A step in a combination that holds a base recipe's ingredients and instructions, multiplied by the factor. It does not
follow later changes to the base recipe by itself.
_Avoid_: Expansion, embedded recipe

**Link line**:
The first line of a copy, naming its base recipe and factor. It is what makes a step recognizable as a copy.

**Refresh**:
To rebuild a copy from the base recipe as it is now.
_Avoid_: Sync, re-expand

### Changing recipes

**Draft**:
A recipe as Claude writes and edits it, before anything is checked against Tandoor.
_Avoid_: Input, proposal

**Row**:
A step or an ingredient as Tandoor holds it. It stays the same one while its name, text or amount changes.
_Avoid_: Record, entry

**Pair**:
A step or an ingredient of a draft or snapshot together with the row it continues. What has no pair is new or removed.
_Avoid_: Match (that is for foods and units), mapping

**Unmanaged field**:
A part of a Tandoor recipe that drafts do not carry, such as whether a step shows its ingredients table.
_Avoid_: Extra field, metadata

**Plan**:
A checked draft with everything saving it would do. A plan creates, updates or restores a recipe, and writes nothing.

**Changes**:
The differences between a recipe as it is in Tandoor and as a plan would leave it. This is what the cook approves.
_Avoid_: Delta, patch

**Snapshot**:
The full state of a recipe saved just before the connector changed it.
_Avoid_: Backup, version

**Restore**:
A plan that brings a recipe back to a snapshot.
_Avoid_: Undo, rollback

### Foods, units and keywords

**Stored name**:
The exact spelling under which Tandoor holds a food, unit or keyword.
_Avoid_: Canonical name

**Match**:
The stored food or unit that a name in a draft stands for. A match is sure, unsure, or absent (new).

**Near-duplicates**:
Two stored foods, units or keywords whose names differ only in case, punctuation or umlaut spelling.
_Avoid_: Twins

**Decision**:
The cook's answer to an unsure match or a taken recipe name: use an existing one, create, rename, or abort.
_Avoid_: Resolution, choice
