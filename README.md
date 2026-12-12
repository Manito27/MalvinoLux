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

## Pagamentos PaySuite e dinheiro físico

O checkout aceita M-Pesa, e-Mola e cartão bancário através do PaySuite. O backend cria o pagamento, guarda o `checkout_url` e redireciona o cliente para o checkout seguro. Depois, o PaySuite chama o webhook assinado em `/api/v1/payments/paysuite/webhook/`; só pagamentos confirmados disponibilizam a factura PDF.

Para dinheiro físico, o cliente regista a encomenda como pendente. No painel administrativo, abre `Pagamentos` e clica em `Aprovar dinheiro` depois de receber o valor. A encomenda passa a processamento e a factura fica disponível no histórico do cliente.

No `.env` do backend, configura as credenciais fornecidas pela conta empresarial PaySuite:

```env
PAYSUITE_API_URL=https://paysuite.tech/api/v1
PAYSUITE_API_TOKEN=token_do_paysuite
PAYSUITE_WEBHOOK_SECRET=segredo_do_webhook
PAYSUITE_WEBHOOK_URL=https://malvinolux.onrender.com/api/v1/payments/paysuite/webhook/
PAYSUITE_RETURN_URL=https://malvinoluxe.vercel.app/?payment=complete
```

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

O PaySuite não disponibiliza sandbox; usa uma conta empresarial e testa com cuidado antes de publicar.

## Pagamentos com Stripe

O checkout **Cartão Visa** abre uma página hospedada pela Stripe e cobra em meticais (MZN).
A Stripe disponibiliza o tipo de pagamento `card`, que aceita Visa e pode aceitar outras bandeiras
conforme a conta. O backend confirma o valor e a moeda da sessão antes de atualizar a encomenda.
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

MZN é uma [moeda de cobrança suportada](https://docs.stripe.com/currencies).
Confirma a [disponibilidade na jurisdição da empresa](https://stripe.com/global)
antes de ativar pagamentos reais. Moçambique não consta da lista pública de países
com abertura direta de conta Stripe Payments.

Para mostrar **Pagamento internacional**, define `STRIPE_SETTLEMENT_CURRENCY=eur` se o EUR
for uma moeda de liquidação da tua conta. A Stripe permite que o cliente pague na moeda-base
da sessão ou na moeda local quando elegível. O checkout usa uma [cotação da Stripe](https://docs.stripe.com/payments/currencies/localize-prices/fx-quotes-api)
para calcular os preços na moeda-base da sessão e [Adaptive Pricing](https://docs.stripe.com/payments/currencies/localize-prices/adaptive-pricing.md?payment-ui=stripe-hosted)
para os apresentar na moeda do cliente. Concede à chave restrita do backend acesso para criar
cotações FX e sessões de Checkout. Ativa os métodos pretendidos nas [configurações da Stripe](https://dashboard.stripe.com/settings/payment_methods).
A encomenda e a factura continuam denominadas em MZN. O pagamento directo em MZN está disponível
através de **Cartão Visa**.

Em sandbox, usa um cliente com um e-mail como `teste+location_PT@example.com` ou
`teste+location_US@example.com` para simular a moeda e os métodos apresentados nesse país.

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
