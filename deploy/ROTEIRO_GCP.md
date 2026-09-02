# Roteiro de implantação — Google Cloud

Sequência completa para colocar a coleta em produção. Cada etapa tem uma
verificação; não avance sem que ela passe.

---

## 0. Antes de começar

- [ ] Repositório privado criado no GitHub e o projeto enviado (§1)
- [ ] Alerta de orçamento configurado (Faturamento → Orçamentos, R$ 300, só alertas)
- [ ] API wallet da Hyperliquid **nova**, com validade cobrindo os 15 dias
- [ ] Duas verificações criadas no Healthchecks.io (coletor e reserva)

---

## 1. Publicar o código

No GitHub, crie um repositório **privado** chamado `hyperliquid-audit-bot`.
Depois, no seu computador:

```bash
cd C:\Users\muril\claude\hyperliquid-audit-bot
git remote add origin https://github.com/mognon-murilo/Hyperliquid-audit-bot.git
git branch -M main
git push -u origin main
```

**Verificação:** o repositório no GitHub mostra 20 arquivos e **nenhum `.env`**.

---

## 2. Criar as VMs

O repositório é **privado**, então o Cloud Shell precisa autenticar no GitHub.
O jeito mais simples é usar um token de acesso pessoal apenas nesta etapa:

No GitHub, vá em **Settings → Developer settings → Personal access tokens →
Fine-grained tokens**, crie um token com acesso somente-leitura ao repositório
`Hyperliquid-audit-bot` e validade curta (7 dias bastam).

Abra o **Cloud Shell** no console do GCP (ícone `>_` no topo) e execute,
colando o token quando o Git pedir a senha (o usuário é o seu login do GitHub):

```bash
git clone https://github.com/mognon-murilo/Hyperliquid-audit-bot.git
cd Hyperliquid-audit-bot
bash deploy/gcp_provisionar.sh
```

**Verificação:** o script imprime as duas instâncias com status `RUNNING` e o
IP interno da primária. **Anote esse IP.**

---

## 3. Provisionar a PRIMÁRIA

```bash
gcloud compute ssh coletor-primaria --zone=southamerica-east1-a
```

Já dentro da VM, gere uma chave SSH e cadastre-a no GitHub — ela servirá tanto
para clonar o código quanto, depois, para enviar os backups:

```bash
ssh-keygen -t ed25519 -N "" -f ~/.ssh/id_ed25519 && cat ~/.ssh/id_ed25519.pub
```

Copie a chave pública exibida e adicione em **GitHub → Settings → SSH and GPG
keys → New SSH key**, com um nome como `vm-primaria-gcp`. Depois:

```bash
git clone git@github.com:mognon-murilo/Hyperliquid-audit-bot.git
cd Hyperliquid-audit-bot
nano .env
```

Preencha o `.env` com quatro linhas (a chave é a da **API wallet**, nunca a da
carteira principal):

```
HL_PRIVATE_KEY=0x...
HL_ACCOUNT_ADDRESS=0x...
HEALTHCHECK_URL=https://hc-ping.com/uuid-do-coletor
INSTANCE_ID=vm-primaria
```

Depois:

```bash
chmod 600 .env
sudo bash deploy/setup_vm.sh primaria
```

**Verificação:**

```bash
.venv/bin/python main.py verify
```

Deve mostrar o colateral disponível e terminar com
`[OK] Ordem ... aceita e cancelada. Configuracao VALIDA.`

---

## 4. Provisionar a RESERVA

```bash
gcloud compute ssh coletor-reserva --zone=southamerica-east1-a
```

Mesma sequência, trocando `INSTANCE_ID=vm-reserva` e o `HEALTHCHECK_URL` pelo
da reserva. No provisionamento, informe o IP anotado na etapa 2:

```bash
sudo bash deploy/setup_vm.sh reserva http://IP_INTERNO_DA_PRIMARIA:8787/liveness
```

**Verificação:** a partir da reserva, alcançar o endpoint da primária:

```bash
curl http://IP_INTERNO_DA_PRIMARIA:8787/liveness
```

Só funciona depois que a primária estiver rodando (etapa 5). Se falhar
**depois** disso, o problema é firewall.

---

## 5. Configurar o backup externo

Na **primária**, edite a unidade de backup e descomente o destino Git:

```bash
sudo nano /etc/systemd/system/hyperliquid-backup.service
```

```
Environment=BACKUP_GIT_REMOTE=git@github.com:mognon-murilo/tcc-dados.git
Environment=BACKUP_HEALTHCHECK_URL=https://hc-ping.com/uuid-do-backup
```

Crie o repositório `tcc-dados` (privado) e uma chave de deploy com permissão de
escrita. Depois:

```bash
sudo systemctl daemon-reload
sudo systemctl start hyperliquid-backup.service
journalctl -u hyperliquid-backup -n 20 --no-pager
```

**Verificação:** o log termina com `Backup concluido e verificado.` e o
commit aparece no repositório `tcc-dados`.

---

## 6. Iniciar a coleta

Na primária:

```bash
sudo systemctl start hyperliquid-bot hyperliquid-watchdog
```

Na reserva:

```bash
sudo systemctl start hyperliquid-standby
```

**Verificação após 5 minutos:**

```bash
# primária — deve acumular amostras
.venv/bin/python main.py report

# reserva — deve estar OCIOSA, sem amostras
journalctl -u hyperliquid-standby -n 5 --no-pager
ls data/logs/
```

A reserva deve conter apenas `failover_*.csv`. Se houver `latency_*.csv`, ela
se promoveu indevidamente — investigue o firewall antes de prosseguir.

---

## 7. Piloto de 48 horas

Deixe rodando dois dias antes de declarar iniciada a janela oficial. Confira:

- Memória estável (`systemctl status hyperliquid-bot` — deve ficar ~100 MB)
- Sem lacunas nos dados
- Backup diário executando (`systemctl list-timers hyperliquid-backup`)
- Healthchecks em verde

---

## 8. Encerramento

Ao terminar os 15 dias, baixe os dados **antes** de destruir as instâncias:

```bash
gcloud compute scp --recurse coletor-primaria:~/Hyperliquid-audit-bot/data/logs ./dados-primaria --zone=southamerica-east1-a
gcloud compute scp --recurse coletor-reserva:~/Hyperliquid-audit-bot/data/logs ./dados-reserva --zone=southamerica-east1-a
```

Só então:

```bash
gcloud compute instances delete coletor-primaria coletor-reserva --zone=southamerica-east1-a
```

Disco parado continua sendo cobrado — desligar não basta, é preciso destruir.
