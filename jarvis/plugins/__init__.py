"""Plug-in layer. A plug-in is a manifest of tools. Nothing is exposed to a
model until the owner approves the plug-in: read tools first, write tools
only after a separate approval. Write tools still go through the approval
gate on every call."""
