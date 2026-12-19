# KonnDCUI 0.5.1 — Konnecta Consultoria

[English README](README.md)

Independent local terminal console for Proxmox VE and Proxmox Backup Server.
No graphical desktop, browser, API token or external Python dependencies.
English UI for possible future international distribution. No official affiliation
with Proxmox.

## Créditos do projeto

- **Gilberto Ferreira — Konnecta Consultoria Ltda.** — idealizador e mantenedor do projeto.
- **[ChatGPT (OpenAI)](https://chatgpt.com/)** — colaborador de desenvolvimento com inteligência artificial, auxiliando na implementação, testes automatizados e documentação. A coautoria dos commits é registrada pelo [conector oficial ChatGPT Codex](https://github.com/apps/chatgpt-codex-connector).

## Capturas de tela

Painel do Proxmox VE (v0.5.1), em um ambiente de testes.

![Visão geral do KonnDCUI no Proxmox VE](docs/screenshots/pve-overview.webp)

Outras telas: [Rede (F2)](docs/screenshots/pve-network.webp) · [Serviços (F3)](docs/screenshots/pve-services.webp) · [Armazenamento (F4)](docs/screenshots/pve-storage.webp) · [Workloads (F5)](docs/screenshots/pve-workloads.webp).

## Preview release / versão experimental

Validado em Debian genérico, testes unitários e pseudo-terminais em modo demo.
O PAM, systemd, registros nativos de storage, alterações reais de configuração e reinicialização ainda precisam
de teste integrado em uma VM PVE/PBS descartável. Alvo: PVE 9 e PBS 4.2.
Não instale diretamente em produção. Não há alteração automática de SSH ou rede
ao instalar/atualizar o pacote.

## Instalação e atualização

Copie o pacote e, a partir de SSH ou tty2, execute como root:

    apt install ./konndcui_0.5.1_all.deb

Se já ativou a versão 0.1.0 ou 0.2.0 no tty1, basta reiniciar a unidade getty para carregar
a nova aplicação:

    systemctl restart getty@tty1.service

O restart encerra sessões existentes em tty1. Nunca execute a partir de tty1
e verifique se ninguém está utilizando esse console.
A instalação não reinicia automaticamente serviços ou altera configurações de rede.

Para testar sem alterar o sistema:

    konndcui --demo pve
    konndcui --demo pbs

Pressione F11/C (Configuração) ou F12/P (Energia) e use a senha fictícia **demo**.
Em modo demo, todas as operações administrativas são simuladas.
Q sai do modo manual.

Para dados reais:

    konndcui
    konndcui --snapshot

O console administrativo real requer root e um terminal virtual local
(/dev/tty1, /dev/tty2 etc.). Um terminal SSH/pty não pode usar F11/F12.

## Ativar no console físico

Primeiro confirme acesso SSH, IPMI/KVM ou autenticação no tty2 (Ctrl+Alt+F2).
A partir do SSH ou tty2:

    konndcui-console enable
    systemctl restart getty@tty1.service

O primeiro comando instala um drop-in próprio para getty@tty1, sem modificar
arquivos originais do systemd. O segundo encerra a sessão existente em tty1;
é opcional (a configuração também vale no próximo boot).
A interface é exclusiva do tty1 padrão; consoles seriais/SOL não foram validados.

F10 / Ctrl+Alt+F2 abre o login Linux nativo de contingência. Ctrl+Alt+F1 retorna
ao dashboard. Faça logout do tty2 antes de voltar. Não há autologin.
O wrapper tenta executar agetty normal se o dashboard for encerrado ou falhar.
A tela pública exibe dados técnicos a quem tem acesso físico ou KVM/BMC:
proteja esse acesso.

## Atalhos

| Tecla | Ação |
|---|---|
| F1 / 1 | Overview |
| F2 / 2 | Rede, IPs, gateways, DNS, interfaces |
| F3 / 3 | Serviços |
| F4 / 4 | Storage local, ZFS, Ceph, datastores |
| F5 / 5 | Workloads, cluster/quorum, VM/CT, tarefas PBS |
| R | Atualizar |
| F10 / L | Login de contingência no tty2 |
| F11 / C | Configuração, autenticada como root |
| F12 / P | Shutdown/reboot, autenticados como root |
| Q / Esc | Sai da execução manual (não encerra o console gerenciado) |

Os rótulos das abas e do rodapé correspondem às teclas F1–F5, em sequência.
F6 (Storage) e F8 (Workloads) continuam aceitos como atalhos adicionais.
F4 agora abre Storage; Services passou para F3.
Use setas / PgUp / PgDn nas páginas. Em menus use setas, Enter ou número.
A partir da versão 0.5.1, itens selecionados usam amarelo em negrito sobre
fundo preto, mantendo o marcador `>` nos menus para facilitar a leitura.
Esc ou seta esquerda volta ao menu anterior; Esc no menu principal bloqueia.
Ctrl+U limpa o campo; Backspace edita.
A interface tem autenticação independente para F11 e F12.

## F11: configuração administrativa

A senha do root é validada pelo PAM local, serviço /etc/pam.d/konndcui.
O arquivo usa pam_unix.so (sem nullok ou pam_rootok) e inclui common-account.
O root deve possuir uma senha válida e a conta deve ser autorizada pelo PAM.
Não usa senha do realm PVE nem TOTP web. Não existe senha própria do KonnDCUI.
Se um ambiente tem política PAM especial que exige desafios adicionais, a
implementação atual falha fechada quando recebe mais de um prompt secreto.
Não altere a stack PAM para contornar autenticação.
F11 abre um menu hierárquico com categorias Network & hostname, Services & SSH,
Storage management, Diagnostics e System logs. A seleção fica destacada e,
ao concluir/cancelar uma ação, retorna ao mesmo submenu mantendo a posição.
Não é preciso repetir a senha enquanto navega na mesma sessão. Esc no menu
principal, troca de VT (detectada pelo console), inatividade ou o prazo máximo
de cinco minutos bloqueiam o acesso. A sessão da configuração nunca é
reutilizada em F12. O modo real exige um VT local ativo; se a ABI Linux de
VT não estiver disponível, mantenha o acesso de contingência via tty2.

### Alterar hostname

- Permite somente hostname curto (1–63 caracteres, minúsculas, dígitos e hífen).
- Altera /etc/hostname e a entrada correspondente de /etc/hosts, preservando
  domínio existente e demais mapeamentos.
- Não muda o hostname em memória: a alteração será efetivada no próximo reboot.
- PVE: somente nó comprovadamente standalone, vazio (inclusive sem VMs/CTs
  desligados), sem configuração Ceph, sem outros diretórios de nós no pmxcfs,
  sem referências/configurações locais de nó detectadas, sem TLS personalizado.
  O nome antigo poderá continuar presente no pmxcfs: não apaga/move nenhum
  arquivo do Proxmox automaticamente. Após reboot, validar novo nó, serviços,
  resolução de nome e certificados. Se necessário, tratar certificados conforme
  documentação oficial.
- PBS: servidor standalone, sem Ceph e sem tarefas em execução reportadas.
  A troca do nome pode exigir atualização de certificados, DNS, clientes e
  referências remotas. O programa não regenera certificados automaticamente.

### Alterar IPv4 de gerenciamento/gateway

- Somente stanza IPv4 estática existente e simples em /etc/network/interfaces,
  com interface escolhida pelo operador. Exige CIDR válido e gateway dentro
  da sub-rede, ou vazio. Preserva bridges, bonds, portas, VLANs, IPv6 e demais
  stanzas; recusa arquivos de inclusão ativos, hooks e configuração ambígua.
- Atualiza /etc/hosts quando o IP da interface coincide com a entrada única
  do hostname atual; não adivinha qual interface gerencia o Proxmox.
- Requer host standalone sem Ceph, sem interfaces.new pendente; no PVE todos
  os guests precisam estar parados, e no PBS as tarefas devem estar ociosas.
- A gravação é persistente, mas **não executa ifreload nem reinicia networking**.
  Planeje janela, confirme VLAN, endereço livre, gateway, dependências dos
  clientes, storage e DNS, e use F12 para reiniciar quando for seguro.
- DHCP, IPv6 administrativo, DNS, fontes complexas e alterações de IP em cluster
  não são gerenciadas nesta versão.
- A configuração existente é comparada antes de escrever e copiada para
  /var/lib/konndcui/config-*/ (diretório exclusivo de root). O manifesto lista
  os caminhos originais na ordem em que foram numerados. Arquivos .new contêm
  conteúdo proposto, os demais arquivos são cópias do conteúdo anterior.
  Cada substituição é atômica; em erro, é feita tentativa de restaurar os
  arquivos já processados. Não é uma transação imune a falhas de energia.
  Para rollback manual, compare os arquivos e recupere pelos caminhos do
  manifesto a partir de tty2. Reinicialize somente após revisão.

### SSH

Standalone: recomendação/default do menu é SSH desabilitado. Por segurança,
não é imposto automaticamente ao instalar ou atualizar; o administrador
deve autenticar-se em F11 e digitar DISABLE para aplicar persistente.
Uma vez aplicado, ssh.service e ssh.socket (se presentes) são desabilitados e
parados. ENABLE habilita e inicia SSH pelo systemd. As ações verificam o estado
da unidade após a solicitação.
Em cluster PVE, ou se a topologia não puder ser confirmada, a desabilitação
é bloqueada. SSH é necessário para operações do cluster. Em standalone pode
também ser usado por agentes de monitoramento, scripts, SCP e replicação
externa; verifique as dependências. Reative antes de ingressar um nó em cluster.

## F11: armazenamento, diagnóstico, recuperação e logs (0.5.0)

### Storage management

Submenus permitem visualizar configurações existentes (não exibem segredos),
capacidade local via df -l, inventário de discos/partições/filesystems, SMART
de um disco selecionado, ZFS, LVM/LVM-thin, Ceph e multipath. Os comandos
são executados somente quando solicitados; ferramentas ausentes ou saída
não-zero são exibidas, sem inferir um armazenamento saudável. SMART usa
smartctl -n standby,0 -H -A, evitando despertar discos SATA adormecidos
quando suportado; não inicia testes. A sondagem pvesm status é separada e
exige PROBE pois pode tocar armazenamentos remotos. Todos têm timeout. Instale iputils-ping e smartmontools se os comandos
ping/smartctl estiverem ausentes; são dependências opcionais.

Registro de storage via ferramentas nativas, mediante confirmação ADD:

- PVE standalone: Directory em diretório existente vazio, dedicado e montado
  sobre ext4, XFS ou ZFS local em /mnt ou /srv; recusa filesystem raiz,
  symlinks, inclusões/overlap com storage existente. Define is_mountpoint
  para o mount que contém o diretório e restringe o storage ao nó local.
- PVE standalone: NFS via pvesm add nfs, informando servidor, exportação,
  tipo de conteúdo e ID; usa /mnt/pve/<ID>, recusa mount/pasta já existente.
  O driver nativo gerencia o mount. Não são configuradas opções NFS
  arbitrárias nem credenciais.
- PBS standalone: cria um datastore novo em diretório local vazio dedicado,
  usando proxmox-backup-manager datastore create. Não usa reuse ou overwrite.
  Inicialização pode demorar; um timeout/erro não prova que nada foi criado.
  Inspecione a configuração nativa antes de tentar novamente. O fluxo de
  registro de storage existente não formata discos.
- NFS/Directory/PBS recém-registrados exigem validar disponibilidade/capacidade
  antes do uso. Nenhum storage é configurado no boot ou instalação do pacote.
  CIFS, iSCSI, importação de pools, habilitar/desabilitar/desanexar storage
  existente, limpeza de discos e remoção de pools não foram implementados nesta versão.

#### Provision new disk (0.5.0)

Em F11 > Storage management > Provision new disk:

- **PVE Directory**: selecione um disco novo, informe o nome e ext4 ou XFS.
  A API nativa `/nodes/localhost/disks/directory` cria e monta o filesystem
  em `/mnt/pve/<nome>`, com mount persistente gerenciado pelo Proxmox.
  Opcionalmente, registra o storage usando os defaults da API nativa.
- **PVE LVM-thin**: selecione um disco novo, informe o nome e opte por
  registrar o storage. A API nativa `/nodes/localhost/disks/lvmthin`
  cria PV, VG e thin pool locais, próprios para imagens e rootdir de VMs/CTs.
  Não estende um VG existente e não configura storage compartilhado.
- **PBS Directory / Datastore**: usa `proxmox-backup-manager disk fs create`
  com ext4/XFS e monta em `/mnt/datastore/<nome>`. Registro opcional
  como datastore novo. PBS não tem backend LVM-thin para datastores.

- **PVE/PBS ZFS pool (0.5.0)**: use a opção Create ZFS pool. Selecione
  o layout (Single, Mirror, RAID10, RAIDZ1, RAIDZ2 ou RAIDZ3). Enter
  marca/desmarca cada disco e Continue valida a quantidade escolhida.
  A ordem de seleção é preservada, e no RAID10 são exibidos os pares de
  mirror. A API nativa usa Single para exatamente um disco; não há stripe
  RAID0 multidisco nesta versão. Escolha nome, compressão (LZ4 por padrão),
  ashift (12 por padrão se os setores permitem; opções inferiores ao maior
  setor físico/lógico detectado são recusadas) e registro opcional.
  PVE usa `/nodes/localhost/disks/zfs` e registra um storage zfspool
  para imagens/rootdir de VMs e CTs; o dataset raiz monta em `/<nome>`.
  PBS usa `proxmox-backup-manager disk zpool create` e monta em
  `/mnt/datastore/<nome>`, com registro opcional como datastore. A confirmação
  da criação ZFS é **ERASE <nome-do-pool>**, após revisar todos os discos.
  Single não oferece redundância; no RAID10 a tolerância depende dos pares.
  Tamanhos diferentes geram aviso, e devem ser avaliados pelo operador.
  A criação verifica que o pool está ONLINE, o dataset montado com
  filesystem ZFS e, se solicitado, a configuração de storage/datastore.
  ZFS precisa estar disponível no host; utilize discos diretamente acessíveis,
  preferencialmente HBA/JBOD, não volumes de RAID de hardware. O programa
  não identifica com certeza todo controlador RAID ou armazenamento remoto.
  Não cria dRAID, não importa ou altera pools existentes, não adiciona
  vdevs, discos de cache/log ou hot spares, nem permite forçar criação.

A função é autenticada via PAM root e limitada a hosts standalone
verificados. Só permite dispositivos inteiros, locais, não removíveis e
graváveis, classificados como livres pelo inventário nativo, sem partições,
assinaturas detectadas pelo wipefs em modo somente leitura, mountpoints,
holders/slaves ou mapeamentos multipath. Consulta também descritores de
bloco de processos locais e referências a discos raw nas configurações de
VMs/CTs PVE; se não conseguir consultar, recusa a criação. Discos de transporte desconhecido
são bloqueados, assim como os dispositivos SAN identificáveis, volumes
existentes e OSDs identificados. Discos com GPT mesmo vazia não são oferecidos.
Não existe botão de forçar limpeza ou reaproveitar disco usado.

O operador confere dispositivo, capacidade, modelo, serial ou WWN e destino,
e digita **ERASE /dev/sdX** (Directory/LVM-thin, substituindo pelo dispositivo real)
ou **ERASE <nome-do-pool>** (ZFS). Enter na
revisão continua e Esc cancela. A seleção e identidade são verificadas de novo
imediatamente antes da chamada nativa. **A operação destrói o conteúdo do disco
selecionado.** As verificações não provam que um disco não contém dados sem
assinatura, nem detectam todos os possíveis usos remotos. Confirme que é um
disco realmente novo, exclusivo, e que não existe outro administrador
manipulando o dispositivo. Não tente provisionar LUNs SAN.

A criação pode levar minutos. O KonnDCUI não faz nova tentativa automática
nem limpa a configuração se ocorrer timeout/falha; verifique as tarefas
nativas antes de tentar novamente. Em sucesso, confere mount/pool e,
se solicitado, registro. Valide a saúde do storage e os tipos de conteúdo
antes de usá-lo. O modo demo usa somente discos fictícios. Validação automatizada
com mocks/PTY, não em um host Proxmox real; teste em uma VM descartável
com discos adicionais vazios antes de implantar em produção.

### Diagnostics

Teste dos gateways padrão detectados, até três resolvers (ICMP, não consulta
DNS) e resolução NSS do hostname local. Também ping de IP informado, resolução
de nome informado via getent, contadores/MTU dos links, estado Corosync/quorum,
Ceph e discos. Ferramentas em falta ou falhas são exibidas; ICMP filtrado
não prova que um serviço está indisponível. Não há testes automáticos
de jumbo frames nem de conectividade de cada OSD/cluster link.

### Services & SSH

Menu de status, SSH e recuperação seletiva. Pode reiniciar somente pveproxy,
pvestatd, pvedaemon, proxmox-backup-proxy e proxmox-backup, conforme o produto.
Não reinicia Corosync, Ceph, HA, pmxcfs ou networking. Confirmação RESTART
obrigatória; pvedaemon e serviços PBS são bloqueados se há tarefas ativas
ou falha na consulta. O estado do serviço é consultado após a solicitação.
Reinício de proxy/agente pode interromper sessões e solicitações web;
planeje a operação. Não é garantia de saúde das VMs/CTs ou backup.

### System logs

Visualização de até 150 entradas do boot atual via journalctl: sistema,
kernel, avisos/erros, unidades selecionadas do Proxmox, Corosync/HA (quando
aplicável). Setas, PgUp/PgDn, Home/End permitem rolar; Enter/Esc retorna
ao submenu. O leitor não abre pager externo, shell ou executa conteúdo dos
logs. Logs são acessíveis apenas na configuração autenticada.
Exportação de suporte/logs, senha root, edição de DNS/NTP e gerenciamento
de VMs/CTs continuam na lista de versões posteriores.

## F12: energia

A partir do dashboard, F12 solicita novamente a senha root. Escolha reboot
ou poweroff, depois digite REBOOT ou POWEROFF exatamente para confirmar.
Ambas usam systemctl sem force. Não há preflight automático de HA, quorum,
Ceph, VMs/CTs ou tarefas PBS antes de desligar. O operador deve assegurar
uma janela segura. Cancelar, senha inválida ou timeout não solicita ação.
O antigo konndcui --admin continua disponível para shell root já autenticado.

## Desativar / rollback do console

A partir de SSH ou tty2:

    konndcui-console disable
    systemctl restart getty@tty1.service

Se quiser remover:

    apt remove konndcui

A remoção retira apenas o drop-in próprio e não reinicia tty1 automaticamente
para evitar interromper sessões. Se houver edição externa, preserva o arquivo
e aborta a remoção. Em caso de problema, verifique manualmente o drop-in:

    /etc/systemd/system/getty@tty1.service.d/90-konndcui.conf

Se pertencer exclusivamente ao KonnDCUI, remova somente esse arquivo e aplique
systemctl daemon-reload e systemctl restart getty@tty1.service a partir de SSH
ou tty2. Outros drop-ins não devem ser removidos.

Desativar/remover KonnDCUI não reverte hostname, IP ou SSH alterados previamente.
As cópias de configuração são conservadas para recuperação.

## Coleta e limitações do dashboard

- Coleta assíncrona (intervalo de 30 s após terminar), timeout por comando.
- Não precisa de rede para iniciar; consultas a cluster/Ceph podem falhar e
  são exibidas como indisponíveis.
- URL candidata é deduzida de interfaces globais UP, priorizando rota padrão;
  não é descoberta definitiva do IP de gerenciamento.
- Storages/datastores configurados não são testados quanto a disponibilidade,
  SMART ou capacidade de S3. O programa evita df de volumes externos.
- Total PVE representa recursos reportados pelo pvesh; PBS exibe até
  25 tarefas recentes e jobs reportados, não uma auditoria de backups.
- Temperatura depende de sensores disponíveis; RAM estimada via MemAvailable.
- PVE e PBS no mesmo host ainda requerem validação adicional.

Referências oficiais usadas no desenvolvimento:
- https://pve.proxmox.com/pve-docs/pve-admin-guide.pdf
- https://pbs.proxmox.com/docs/network-management.html
- https://pbs.proxmox.com/docs/storage.html
- https://pbs.proxmox.com/docs/proxmox-backup-manager/synopsis.html
- https://pbs.proxmox.com/wiki/HTTPS_Certificate_Configuration
- https://man7.org/linux/man-pages/man3/pam_start.3.html

## Build / development

    python3 -m unittest discover -s tests -v
    python3 tests/smoke_tui.py
    python3 tests/smoke_provision.py
    python3 tests/smoke_zfs.py
    ./build.sh

Código-fonte licenciado sob a [GNU General Public License v3.0](LICENSE).
