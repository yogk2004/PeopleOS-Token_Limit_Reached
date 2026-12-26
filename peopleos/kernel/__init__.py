"""The PeopleOS kernel: the small, stable core.

Packs never import private kernel internals; they use the documented extension points
(workflow YAML, skill manifests, agent manifests, connector manifests, policy files).
A CI check fails if adding a pack changes anything under this directory.
"""
