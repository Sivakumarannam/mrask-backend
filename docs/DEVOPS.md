# DevOps guide

How this API is built, tested, packaged and deployed.

```
 git push / PR ──► Jenkins ──► test ──► docker build ──► push to Docker Hub ──► approval ──► Ansible deploy
                                                                                          │
              Terraform (once) ──► AWS EC2 + Elastic IP + security group ─────────────────┘
```

| Piece | Where | What it does |
|---|---|---|
| Docker | `Dockerfile`, `docker-compose.yml` | Container image for the API; local stack with PostgreSQL and an optional Ollama LLM |
| CI (GitHub) | `.github/workflows/backend-ci.yml` | Runs the Django tests on every push and pull request |
| CI/CD (Jenkins) | `Jenkinsfile` | Test, build image, push, approve, deploy |
| Ansible | `ansible/` | Installs Docker on the server and runs the API and PostgreSQL containers |
| Terraform | `terraform/` | Creates the AWS server (EC2, Elastic IP, security group, key pair) |
| Keep-alive | `.github/workflows/keep-alive.yml` | Pings `/api/health/` so a free Render instance does not sleep |

## 1. Run it locally with Docker

```powershell
docker compose up --build                  # API at http://localhost:8000, PostgreSQL included
curl http://localhost:8000/api/health/
```

Optional real LLM for the RAG endpoint:

```powershell
docker compose --profile llm up --build
docker compose exec ollama ollama pull qwen2.5:3b     # one-off model download
```

The compose file sets `OLLAMA_READ_TIMEOUT=90`, because a small model on CPU can take several seconds to produce its
first token (the default of 4 s would make the API give up and fall back to extractive answers).
Without the `llm` profile the RAG endpoint still works: it returns the best-matching sentences from the document.

## 2. Jenkins pipeline

Create a **Multibranch Pipeline** job pointing at this repository (the `when { branch 'main' }` conditions need it).

Jenkins needs: plugins *Pipeline, Docker Pipeline, Credentials Binding, SSH Agent*; and these credentials:

| Credential id | Type | Content |
|---|---|---|
| `dockerhub` | Username + password | Docker Hub user and access token |
| `deploy-ssh-key` | SSH private key | Key of the `ubuntu` user on the server |
| `ansible-inventory` | Secret file | A copy of `ansible/inventory.ini.example` with the real IP |
| `ansible-secrets` | Secret file (YAML) | `vault_django_secret_key` and `vault_db_password` |

Stages: **Test** (inside `python:3.11-slim`) → **Build image** → **Push image** (main only) → **Approve deploy**
(manual gate) → **Deploy** (Ansible, main only). The Deploy agent needs the `docker` CLI and `ansible` installed.

## 3. Provision the server with Terraform

```powershell
cd terraform
copy terraform.tfvars.example terraform.tfvars     # fill in your SSH public key and your own IP (admin_cidr)
terraform init
terraform plan
terraform apply
terraform output ansible_inventory                 # paste into ansible/inventory.ini
```

`admin_cidr` cannot be `0.0.0.0/0` (enforced by a validation rule), so SSH is only open to your address. State files and
`*.tfvars` are git-ignored. This creates billable AWS resources; `terraform destroy` removes them.

## 4. Deploy with Ansible

Ansible's control node needs Linux or macOS (or WSL on Windows).

```bash
cp ansible/inventory.ini.example ansible/inventory.ini       # set the server IP
cp ansible/group_vars/vault.yml.example ansible/group_vars/vault.yml
ansible-vault encrypt ansible/group_vars/vault.yml
ansible-galaxy collection install -r ansible/requirements.yml
ansible-playbook -i ansible/inventory.ini ansible/deploy.yml --ask-vault-pass -e image_tag=latest
```

The playbook installs Docker, creates a network, starts PostgreSQL (data in a named volume) and the API on port 80,
then waits for `/api/health/` to answer. Edit `ansible/group_vars/all.yml` for hostnames and CORS origins.

## 5. Render cold starts

Free Render web services sleep after about 15 minutes without traffic and need up to a minute to wake up, which makes
the first RAG or weather request slow. Options, cheapest first:

1. **Warm-up from the site** (already done): the frontend pings `/api/health/` when the site opens, so the server is
   usually awake by the time a visitor reaches a demo.
2. **Keep-alive pings** (`keep-alive.yml`, or a free monitor such as UptimeRobot every 5 minutes).
3. **Paid always-on instance** on Render, or run this container on the AWS server from sections 3 and 4 (always on).

## What has and has not been tested

- Django tests (`python manage.py test`) and `collectstatic` run locally.
- YAML files parse; the Docker image build, `docker compose`, the Jenkins pipeline, `terraform validate/apply` and
  `ansible-playbook` were **not** run on the machine these files were written on (no Docker daemon, Terraform or Linux
  Ansible controller there). Run them once and fix anything environment-specific before relying on them.
