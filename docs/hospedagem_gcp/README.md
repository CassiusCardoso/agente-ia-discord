# Hospedagem no Google Cloud (VM e2-micro)

Decisão de 2026-10-27: sair do Railway (plano gratuito expirou) e rodar o bot numa VM do Google Cloud, com os créditos do Google Developer Program (AI Pro).

## Por que não as outras opções

- **Railway Free:** 0,5 GB de RAM e US$ 1 de crédito por mês; não cobre um bot ligado o mês todo.
- **Vercel, Render Free, Koyeb Free:** desligam por inatividade ou não mantêm processo ligado; o bot precisa de conexão permanente com o Discord e de disco para os SQLite.
- **Cloud Run:** ligado o tempo todo sai caro e não tem disco persistente.
- **Oracle Always Free:** a Oracle pode recuperar VMs consideradas ociosas.

## Configuração da VM

| Item | Valor |
|---|---|
| Projeto / nome | `agente-discord-vm` / `agente-discord` |
| Região | `us-central1` (Iowa), uma das 3 regiões do nível gratuito |
| Máquina | e2-micro (0,25 vCPU de base, picos até 2; 1 GB de RAM) |
| Sistema | Debian 13 |
| Disco | padrão (HDD), 20 GB (o nível gratuito dá 30 GB de disco padrão) |
| Firewall | sem HTTP/HTTPS: o Cloudflare Tunnel só faz conexões de saída |
| Snapshots | programação automática desligada |
| Conta de serviço | nenhuma |

## Custo e créditos

- Estimativa do console: US$ 6,11 por mês pela VM. É o preço cheio; o desconto do nível gratuito entra na fatura.
- O IP externo (IPv4) deve custar até ~US$ 3,65 por mês, fora do nível gratuito (não confirmado).
- Créditos em 2026-10-27: R$ 329,78 (seis créditos de R$ 59,31 do Developer Program), válidos para todos os serviços do Google Cloud até jul-out/2027, com um novo de R$ 59,31 por mês. Um pool só para VM e Gemini.
- Gemini em outubro: R$ 26,19, totalmente coberto por créditos.
- Pior caso somado (Gemini + VM + IP): ~R$ 60 a 80 por mês, contra R$ 59 que entram por mês e R$ 329 de saldo.
- Alerta: orçamento de US$ 5 com o serviço Compute Engine (criar depois que o serviço aparecer na lista).

## Como o app usa a VM

- O bot só faz conexões de saída (Discord, Gemini, Jira, GitHub).
- O servidor web (aiohttp) precisa de entrada: webhook do GitHub (`/webhooks/github`), dashboard (`/github`) e APIs (`/api/github/*`, `/api/metrics`). O Cloudflare Tunnel dá o HTTPS sem abrir o firewall.
- Os dashboards leem `chamados.db` e `github.db` (SQLite no disco da VM). Um front na Vercel teria que buscar os dados em `/api/github/*` pelo mesmo túnel.
- Embeddings no Gemini; o bot usa ~190 MB de RAM medidos localmente.

## Limitações da e2-micro

- **Memória (1 GB):** é a maior. Um pico sem swap faz o sistema matar o processo. Mitigação: 2 GB de swap.
- **CPU:** 0,25 vCPU de base; vários eventos juntos por muito tempo deixam o bot lento, mas não derrubam.
- **Uma VM só:** sem redundância nem ambiente de teste; cada deploy interrompe o bot por alguns segundos.
- **Região nos EUA:** dashboard mais lento para quem acessa do Brasil.
- **Rede e disco:** 1 GB de saída gratuita por mês; HDD mais lento que SSD.
- **Sem monitoramento:** falta um alerta de queda (checagem externa de `/health`).
- **SQLite no mesmo disco:** se a VM for apagada, chamados e eventos do GitHub se perdem. Backup para o Cloud Storage (5 GB gratuitos).

## Uso esperado e por que a e2-micro basta por ora

- Uso médio/alto esperado: 2 a 3 chamados abertos no mesmo intervalo de 60 min (chamada à API do Jira), mais acessos ao dashboard do GitHub no mesmo período.
- O bot passa quase todo o tempo esperando rede (Gemini ~3 s, Jira, GitHub), com pouca CPU. O que pesa é a memória.

## Plano de testes e critério para trocar de máquina

Decisão: manter a e2-micro e subir de tipo só se os números pedirem.

1. Subir o bot na VM e deixar 2 a 3 dias com uso real.
2. Medir: memória e CPU do container (`docker stats`), uso de swap e falta de memória (`dmesg | grep -i oom`).
3. Simular o pico: 3 chamados quase juntos, 3 acessos ao dashboard e um `/github/stream` aberto; ver se a resposta no Discord passa de ~10 s.
4. Trocar para e2-small (2 GB, ~US$ 13/mês, coberto pelos créditos) se: memória acima de ~80% por muito tempo, swap em uso contínuo, qualquer reinício por falta de memória, ou respostas consistentemente acima de 10 s. A troca é parar a VM, mudar o tipo e ligar de novo (~2 min); disco e dados permanecem e o IP muda, o que não importa com o túnel.

## Deploy contínuo

Fluxo: push na `main` -> GitHub Actions roda `pytest` -> SSH na VM -> `scripts/deploy_vm.sh` (fetch do SHA, `docker build`, recria o container). Arquivo: `.github/workflows/deploy.yml`.

**Secrets** (Settings > Secrets and variables > Actions): `VM_HOST` (IP externo da VM), `VM_USER` (usuário SSH), `VM_SSH_KEY` (chave privada).
**Variables:** `VM_APP_DIR` (clone do repo na VM), `VM_CONTAINER` (nome do container), `VM_ENV_FILE` (caminho do `.env` na VM).

Preparar a chave:
1. `ssh-keygen -t ed25519 -f deploy_key -N ""` (par dedicado ao deploy).
2. Pública (`deploy_key.pub`) em `~/.ssh/authorized_keys` do `VM_USER` na VM; privada (`deploy_key`) no secret `VM_SSH_KEY`. Apague os arquivos locais depois.
3. `VM_USER` precisa estar no grupo docker (`sudo usermod -aG docker <usuario>`).
4. O firewall do GCP precisa liberar a porta 22 (regra `default-allow-ssh`).
5. O repo é privado: a VM lê o GitHub com uma deploy key só de leitura (`~/.ssh/github_repo`, apontada em `~/.ssh/config` para `github.com`; pública em Settings > Deploy keys). Teste: `git -C ~/agente fetch origin main`.

**Dados:** o script monta `$DATA_DIR` (padrão `~/agente-data`) em `/data` no container, onde ficam `chamados.db` e `github.db` (padrão do app). No primeiro deploy, se esse diretório não existe, copia `/data` do container atual antes de recriá-lo. Se o `.env` define `GITHUB_DB_PATH`/`CHAMADOS_DB_PATH` fora de `/data`, ajuste o volume. A porta 8080 é publicada só em `127.0.0.1` (o Caddy no host faz o proxy). O índice Chroma não é persistido: é refeito na subida.

**Conferir:** `docker ps` (imagem `<container>:<sha curto>`), `docker logs --tail 50 <container>`, `docker inspect -f '{{.Config.Labels.sha}}' <container>`.

**Rollback:** Actions > deploy > Run workflow, informando o SHA anterior (roda os testes e reimplanta). Ou na VM, rápido, sem rebuild: `docker rm -f <container>` e `docker run` com a tag antiga (`docker images <container>`; o script guarda as 3 últimas), mesmos argumentos do script.

## Próximos passos

- Parte 3: Docker, Cloudflare Tunnel, swap de 2 GB, reinício automático (`--restart unless-stopped`), backup dos SQLite para o Cloud Storage.
- Orçamento de US$ 5 no Compute Engine.
- Rotina de métricas (agente ou script), a definir depois; inclui alerta de queda via `/health`.
- Variáveis ao subir: `RAG_BASE=demo` (padrão). A base real só com `RAG_BASE=real` e `RAG_REAL_AUTORIZADO=true`, depois da autorização do RH.
