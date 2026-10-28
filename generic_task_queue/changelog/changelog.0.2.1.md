**Waiting parents no longer stall behind older waiting parents**

A waiting parent completes only through the worker's poll-cycle check,
which took the 10 oldest waiting tasks. Ten old parents each waiting on a
newer waiting child (root → unit → chunk trees) kept that child out of
the batch, so neither could ever complete. Every poll also reloaded the
children of each still-busy parent, with all their columns.

The check now selects only waiting parents none of whose children is
active (`WAITING_CHECK_BATCH_SIZE` per cycle), so the batch goes to
parents that can complete and busy parents are not reloaded.
