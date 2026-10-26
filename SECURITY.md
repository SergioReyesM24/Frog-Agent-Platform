# Security

This is a self-hosted developer preview. Keep it on a controlled network, use one control-plane replica, protect the database and encryption-key backups, and understand the administrative access implied by mounting the Docker socket. Configuration administration and the native task API use separate credentials. They are not enterprise identity or tenant isolation.

Do not post secrets, exploit details, private repository data or operational logs in a public issue. If the eventual public repository offers GitHub private vulnerability reporting, use its Security tab. Until a private reporting channel is established by the owner, request a private contact channel without disclosing vulnerability details. There is currently no published security response SLA or supported-version maintenance commitment; do not infer one from the alpha label.

Rotate exposed provider credentials at their issuer. Restoring encrypted configuration requires the original key. Replacing the key alone does not rotate existing ciphertext. See `docs/guides/product-configuration.md` for backup and restore.
