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

No Render, um endereço do pooler partilhado do Supabase na porta 5432 é usado em modo
transação na porta 6543. O Django liberta a ligação no fim de cada pedido e desativa
cursores de servidor e prepared statements nesse modo.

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

## Preços e pagamentos em euros

O catálogo, as novas encomendas e as novas facturas usam EUR. A migração `0012_catalogue_euro`
converte os preços do catálogo uma vez, à [taxa média de referência](https://www.bancomoc.mz/media/j2gpkm4i/taxas-de-c%C3%A2mbio-de-refer%C3%AAncia-15h30_11122026.pdf)
de 11 de dezembro de 2026 do Banco de Moçambique, de 69,16 MZN por EUR. As encomendas
e os pagamentos anteriores conservam os valores e a moeda originais.

Aplica `python manage.py migrate` antes de servir a versão em EUR. Em produção, coordena a
troca com a suspensão do checkout da versão anterior, que ainda interpreta os preços em MZN.

Para receber transferências bancárias em EUR, define `STORE_EUR_BANK_TRANSFER_ACCOUNT`
com uma conta que aceite essa moeda. Os pagamentos em dinheiro e por transferência ficam
pendentes até o administrador confirmar o recebimento no painel. Após confirmação, a encomenda
passa a processamento e a factura fica disponível no histórico do cliente.

O PaySuite fica disponível para reconciliar pagamentos anteriores em MZN pelo webhook assinado
em `/api/v1/payments/paysuite/webhook/`. As novas encomendas em EUR usam os métodos disponíveis no checkout.

Depois de instalar as dependências, executa a migração:

```powershell
python -m pip install -r requirements.txt
python manage.py migrate
```

Aplica a migração `0010_order_stock_state` na base configurada para o serviço
antes de publicar a versão que reserva stock. A reserva aplica-se a pedidos reais.
O stock reservado passa a vendido quando a cobrança é confirmada e volta a
ficar disponível se o pagamento falhar ou a encomenda pendente for cancelada.
Para dinheiro e transferência, o painel de administração permite confirmar
o recebimento ou cancelar a encomenda pendente. Um pagamento em modo de teste
fica marcado como **Pago de teste**.

## Pagamentos com Stripe

**Cartão Visa** e **Pagamento internacional** abrem uma página hospedada pela Stripe e cobram em EUR.
A Stripe disponibiliza o tipo de pagamento `card`, que aceita Visa e pode aceitar outras bandeiras
conforme a conta. O pagamento internacional apresenta os métodos elegíveis em EUR configurados na
conta Stripe. O backend confirma o valor e a moeda da sessão antes de atualizar a encomenda.
O cliente pode retomar ou cancelar a sessão pelo saco de compras. Se a sessão expirar,
o saco fica disponível para um novo pagamento.

Instala as dependências no ambiente virtual e aplica a migração no ambiente que vai receber pagamentos.

```powershell
python -m pip install -r requirements.txt
python manage.py migrate
```

Para testar localmente, inicia o Django em `127.0.0.1:8000` e o Vite em
`http://localhost:5173`. Usa uma base de dados de teste. Para SQLite, deixa
`DATABASE_URL` vazia no `.env` do Django. O sandbox local confirma o pagamento
ao regressar do Checkout e funciona sem a Stripe CLI.

```env
DJANGO_DEBUG=true
STRIPE_SECRET_KEY=sk_test_…
STRIPE_RETURN_URL=http://localhost:5173/
```

Reinicia o Django após alterar o `.env`. Com um produto no saco, escolhe **Cartão Visa**,
clica no botão **Pagar** para abrir o formulário hospedado pela Stripe e usa o
[cartão de teste Visa da Stripe](https://docs.stripe.com/testing#cards),
`4242 4242 4242 4242`, com uma data futura e um CVC de três dígitos.
O sandbox regista **Pago de teste**. A encomenda só passa a processamento
automático com um pagamento confirmado no modo live.

No Render, configura `STRIPE_SECRET_KEY` e `STRIPE_WEBHOOK_SECRET` com as
credenciais do mesmo ambiente e define
`STRIPE_RETURN_URL=https://malvinoluxe.vercel.app/` ou o URL público da loja.
Cria um webhook de eventos da conta no Dashboard Stripe com eventos snapshot e seleciona os quatro
eventos abaixo.

- `checkout.session.completed`
- `checkout.session.async_payment_succeeded`
- `checkout.session.async_payment_failed`
- `checkout.session.expired`

Aponta o webhook para
`https://malvinolux.onrender.com/api/v1/payments/stripe/webhook/`.
Guarda o segredo de assinatura desse endpoint no Render. O frontend só precisa
do URL da API Django em `VITE_API_BASE_URL` quando o endereço for diferente do padrão.

Ativa os métodos pretendidos nas [configurações da Stripe](https://dashboard.stripe.com/settings/payment_methods).
O checkout mantém EUR como moeda de cobrança em todos os países.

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
