# Malvino Luxe backend

Backend inicial em Django REST Framework, organizado em um projeto (`config`) e uma app (`store`). Os modelos da loja ficam centralizados em `store/models.py`. O projeto usa SQLite quando `DATABASE_URL` não está definida e pode usar o PostgreSQL do Supabase quando essa variável está configurada.

## Ambiente virtual (PowerShell)

```powershell
cd B_store
.\venv\Scripts\Activate.ps1
```

## Instalar dependências

```powershell
python -m pip install -r requirements.txt
```

## Ligar ao Supabase

1. Cria um projeto no Supabase e abre `Connect`.
2. Copia a ligação `Session pooler` para PostgreSQL.
3. Copia `.env.example` para `.env` e substitui `PROJECT_REF`, `SENHA` e `HOST_DO_POOLER`.
4. Executa as migrações.

```powershell
Copy-Item .env.example .env
python manage.py migrate
python manage.py createsuperuser
```

O `.env` está excluído do Git. A ligação usa SSL e o Django continua a usar SQLite quando `DATABASE_URL` está vazia.

## Guardar imagens no Supabase Storage

O campo `Product.image` continua a funcionar com o painel Django. Para enviar os ficheiros para o Supabase Storage, cria o bucket `products`, ativa o protocolo S3 em `Storage > Configuration` e gera as chaves S3. Preenche no `.env` as variáveis `SUPABASE_STORAGE_*` do exemplo. As chaves S3 devem ficar apenas no backend, porque têm acesso de servidor.

Se `SUPABASE_STORAGE_ENDPOINT`, `SUPABASE_STORAGE_ACCESS_KEY_ID` ou `SUPABASE_STORAGE_SECRET_ACCESS_KEY` estiverem vazias, o Django usa `B_store/media` localmente.

Para transferir dados existentes do SQLite para o Supabase, exporta-os antes de mudar a base de dados:

```powershell
python manage.py dumpdata --natural-foreign --natural-primary -e contenttypes -e auth.permission > data.json
```

Depois de configurar `DATABASE_URL` e executar `migrate`, importa-os:

```powershell
python manage.py loaddata data.json
```

## Preparar e iniciar

```powershell
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

O painel Django fica em `http://127.0.0.1:8000/admin/` e o estado da API em `http://127.0.0.1:8000/api/v1/health/`.

## API inicial

- `GET /api/v1/categories/` e `GET /api/v1/products/` são públicos. Produtos aceitam `?search=...` e `?category=<slug>`.
- `POST /api/v1/auth/register/` regista um cliente com `name`, `contact`, `email` e `password`.
- `POST /api/v1/auth/login/` autentica clientes ou utilizadores `is_staff` e devolve um token.
- `GET /api/v1/auth/me/` e `POST /api/v1/auth/logout/` consultam a sessão e terminam o token.
- Clientes autenticados usam `GET /api/v1/cart/`, `/api/v1/cart/items/` e `GET/POST /api/v1/orders/`.
- Utilizadores administradores usam `/api/v1/admin/categories/`, `products/`, `customers/`, `orders/` e `payments/`.

Envia o token no cabeçalho `Authorization: Token <token>` nas rotas protegidas.

## Ligar o frontend

Durante o desenvolvimento, o frontend chama `/api/v1` e `/media` no mesmo host. O Vite encaminha essas rotas para o Django local em `127.0.0.1:8000`, portanto os dispositivos da rede so precisam alcancar a porta 5173. Para outro ambiente, define `VITE_API_BASE_URL`.

O acesso de administrador usa uma conta Django marcada como `is_staff`. Cria essa conta com `python manage.py createsuperuser`; as credenciais de demonstracao antigas do frontend ja nao autenticam.

## Testar transferencia por telefone e factura

Em desenvolvimento local (`DJANGO_DEBUG=true`), o checkout permite simular uma transferencia por telefone para testar a encomenda e abrir a factura PDF. O pagamento fica com estado `Pago de teste`; a factura indica que nenhum valor foi transferido e nao tem valor fiscal. O modo de teste nao confirma pagamentos reais.

Define o numero comercial que deve aparecer ao cliente antes de iniciar o Django:

```powershell
$env:STORE_PAYMENT_PHONE = '+258XXXXXXXXX'
$env:PAYMENTS_TEST_MODE = 'true'
python manage.py migrate
python manage.py runserver 127.0.0.1:8000
```

Substitui `+258XXXXXXXXX` pelo numero de recebimento da loja. Para desativar a simulacao, define `PAYMENTS_TEST_MODE=false`. Em producao, usa sempre `DJANGO_DEBUG=false`; isso desativa o bypass de teste mesmo que `PAYMENTS_TEST_MODE=true`.

## Abrir noutros dispositivos da rede local

O Vite está configurado para escutar na rede. Inicia-o numa janela do PowerShell:

```powershell
cd D:\Projectos\CeyStore\cleystore
npm run dev
```

Se também precisares da API, noutra janela inicia o Django:

```powershell
cd D:\Projectos\CeyStore\B_store
.\venv\Scripts\Activate.ps1
python manage.py runserver 127.0.0.1:8000
```

Liga o telemovel ou computador a mesma rede Wi-Fi e abre `http://10.166.145.140:5173`. A API do dispositivo usa o proxy do Vite; nao precisas abrir a porta 8000 no firewall. Consulta `ipconfig` se o IP mudar.

Se a firewall bloquear conexoes, executa `D:\Projectos\CeyStore\open-local-network.ps1` como administrador numa rede Wi-Fi confiavel definida como Private. O proxy da API tambem usa a porta 5173. Se uma politica de grupo desativar regras locais, o administrador da rede tem de permitir TCP 5173 para a sub-rede local. Para remover a regra local, executa `Remove-NetFirewallRule -DisplayName 'Malvino Luxe local development'` como administrador.

## Estrutura

- `config/`: configurações, URLs e pontos de entrada ASGI/WSGI.
- `store/models.py`: modelos de categorias, artigos, clientes, sacos, encomendas, linhas de encomenda e pagamentos.
- `store/serializers.py`: serialização dos dados da API.
- `store/views.py` e `store/urls.py`: endpoints da API.
- `store/admin.py`: configuração do painel Django Admin.
- `store/migrations/`: migrações dos modelos.

Define `DJANGO_SECRET_KEY`, `DJANGO_DEBUG` e `DJANGO_ALLOWED_HOSTS` no ambiente antes de publicar. A chave padrão está reservada ao desenvolvimento local.
