# infraportal

[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18979/badge)](https://www.bestpractices.dev/projects/18979)

A self-hosted web portal for IT infrastructure teams: one program with a single sign-in and a
single database that bundles 19 applications for inventory, security and operations, requests,
reports and documentation. Each application can be switched on or off individually
([docs/konfiguration.md](docs/konfiguration.md)).

> **The user interface and the documentation are in German.** The German README is
> [README.de.md](README.de.md); the documentation is in [docs/](docs/). Screenshots show made-up data.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/bilder/startseite-dunkel.png">
  <img src="docs/bilder/startseite-hell.png" alt="Start page with personal blocks and application tiles">
</picture>

| [![Certificates](docs/bilder/zertifikate-hell.png)](docs/bilder/zertifikate-hell.png) | [![Tasks](docs/bilder/aufgaben-board-hell.png)](docs/bilder/aufgaben-board-hell.png) | [![Management summary](docs/bilder/management-summary-hell.png)](docs/bilder/management-summary-hell.png) | [![Server record](docs/bilder/server-akte-software-hell.png)](docs/bilder/server-akte-software-hell.png) | [![Monitoring](docs/bilder/monitoring-alarme-hell.png)](docs/bilder/monitoring-alarme-hell.png) |
|---|---|---|---|---|
| Certificates | Tasks | Management summary | Server record | Monitoring |

## Applications

| Application | What it does |
|---|---|
| Certificate inventory | Certificates and expiry dates, tickets before expiry, calendar, CSR templates |
| Firewall management | Firewall rules and connections, tickets for new ports, port check, communication matrix |
| Servers / systems | Operating system, addresses and installed software per server, queried via WinRM or SSH or reported through the API |
| Monitoring | Alerts, acknowledgement, maintenance and notification targets, with bundled Prometheus and Alertmanager |
| Vulnerabilities | Findings of a vulnerability scanner per server and per vulnerability, with due dates |
| ERP databases | State of the databases per ERP system, reported by a script |
| Tickets | Create a task in the ticket system below a user story |
| Directory comparison | Show the directory groups of a user or compare two users; check against target templates |
| Ticket overview | Stale tickets with due dates per priority, figures per project, CSV |
| Directory group watcher | Watches selected directory groups and records who was added or removed |
| Job scheduler | Runs of a job scheduler: failures, hanging and missing jobs as alerts; start approved objects |
| Tasks | Tasks per team: board or Kanban, checklists, comments, recurring tasks |
| Documentation | Guides and emergency plans per team as folders on a share: Markdown, versions, reviews |
| Git | Scripts and other files per team in Git repositories: browse, history, clone and push with personal tokens |
| ERP package deployment | Checklists for the deployment of support packages |
| Licenses and access | Number and expiry of licenses, expiry of tokens and service accounts |
| Reports | Figures of all applications per month or week, vulnerability and ticket reports, as PDF |
| Software | Installers, available updates per server, installation via WinRM, target/actual comparison |
| Directory permissions | Request membership in directory groups, orders as CSV |

Connections to other products (directory service, ticket system, vulnerability scanner, job
scheduler) are optional and described per application in [docs/](docs/).

## Architecture

The browser reaches the portal over HTTPS through a reverse proxy or IIS. The portal is a single
Python process (FastAPI) with one SQLite file; every application has its own path, and scripts
use `/api/v1/` with a token. It ships as a Docker image and as a Windows package for IIS.

## Quick start

Docker, in detail in [deploy/docker/README.md](deploy/docker/README.md):

```bash
cd deploy/docker
cp portal.env.example portal.env && chmod 600 portal.env
docker compose up -d
docker compose exec portal infraportal setup-code
```

Windows Server with IIS: [deploy/windows-iis/ANLEITUNG.md](deploy/windows-iis/ANLEITUNG.md).
Then open the portal in a browser: the first-time setup asks for the setup code and creates the first
admin. Put a reverse proxy with HTTPS in front of it; by default the cookies are only valid over HTTPS.

## Security

Please report vulnerabilities privately, not as a public issue: [SECURITY.md](SECURITY.md). How the portal is secured: [docs/sicherheit.md](docs/sicherheit.md).

## Contributing

Bugs and ideas are welcome as issues, in German or English; please open an issue before a pull request.
Details: [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Changes per version: [src/infraportal/CHANGELOG.md](src/infraportal/CHANGELOG.md).

## License

[MIT](LICENSE). Maintainer: [mZ738](https://github.com/mZ738). The application icons come from Phosphor
Icons (MIT) and Lucide (ISC): [THIRD_PARTY_NOTICES.md](src/infraportal/lizenzen/THIRD_PARTY_NOTICES.md).
