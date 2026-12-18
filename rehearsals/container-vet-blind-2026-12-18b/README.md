# Blind vet clinic practice on the post-attempt-2 harness (2026-12-18, 589ed5e)

Unseen client (Larkspur Veterinary Clinic deposits desk), local Sim Hours stand-in with slow calls, harness in
Docker with OS-user isolation on (server user `harness`, builder `builder`).

- requests right: **20/20**; deliveries answered 40/40, none missed, none over 60 s; re-sends changed nothing
- questions: **60** (maya 24, jun 15, theo 12, ravi 9; was 46 before the discovery changes); Theo's question asked
- v1 gate 40/40 after one repair (planted bugs caught 7/12); v2 gate 41/41 (10/12); change live in 223 s
- the app uses `store.named_lock("ticket:...")` / `("order:...")` only: no product-wide lock
- whole run 1234 s; model cost $3.53; v1 and v2 pushed to the remote

`work/data` (secrets) and `work/products` (git repos) are left out.
