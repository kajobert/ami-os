# Security Policy

## Threat Model

**AMI OS** executes LLM-generated code and compiled skill artifacts inside an unprivileged `bubblewrap` (`bwrap`) sandbox. However, `bwrap` is a process-level containment boundary, not a hardware hypervisor.

- **VM Isolation Required:** Always run AMI OS inside a dedicated virtual machine (see `vm/lima-debian13.yaml` or `vm/Vagrantfile`).
- **Never Run on Bare Host with Secrets:** Do not run AMI OS on a bare host that holds personal SSH keys, cloud credentials, or production secrets.
- **No Unaudited Network Access:** Sandbox execution should remain isolated from sensitive internal networks.

## Responsible Disclosure

If you discover a security vulnerability in AMI OS or **AMIkernel** (`amikernel/`), please report it privately to the maintainer (Robert Kajzer) via GitHub Security Advisories or direct contact before public disclosure.
