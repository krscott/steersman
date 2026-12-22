# Steersman

A **Project** keeps the history of media created with shared generation tools.

## Language

**Project**:
A directory containing media and its **Generation** history. Projects can share the same **Workflows** and models.

**Workflow**:
A reusable description of how to generate media and which inputs the user can change.

**Form**:
The inputs a **Workflow** exposes to the user and how they map to its steps.
_Type_: `Form`

**Form field**:
A user-editable value identified by a key within a **Form** and mapped to a named input on a **Workflow** step.
_Type_: `FormField`

**Preset**:
A named list of value combinations for one or more integer **Form fields**, offered as one choice.
_Type_: `Preset`

**Generation**:
One execution of a **Workflow** with resolved inputs. It can produce multiple outputs.

**Original**:
The full image or text for one output of a **Generation**, including a replacement restored by **Replay**.

**Companion file**:
The authoritative record of one output, including its position in the **Generation**, **Workflow**, **Form**, resolved inputs, model references, tags, and favorite status. It survives removal of the **Original**.

**Source media**:
A file used as input to a **Generation**. It may itself be an **Original** that can be restored by **Replay**.

**Dependency**:
An upstream output used as **Source media** by another **Generation**.

**Batch**:
The outputs produced together by one **Generation**. Each output has a position within the batch.

**Replay**:
Re-execution of a saved **Generation** to restore a missing **Original** in place. The resulting media may differ from the first result.

**Model registry**:
A record of model identities and their known sources, independent of which models are currently installed.

**Favorite**:
An output whose **Original** is protected from garbage collection.

**Garbage collection**:
Removal of eligible **Originals** while retaining their previews and **Companion files**.

**Gallery item**:
One recorded output in a **Project**, even when its **Original** is missing.

**Use as input**:
Fill a compatible **Form field** with a **Gallery item**. Generating with that source creates a **Dependency**.
