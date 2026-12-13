from django.utils import timezone


def _pdf_text(value):
    value = str(value).encode('cp1252', errors='replace').decode('cp1252')
    return value.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')


def _wrap(value, width=76):
    words = str(value).split()
    lines = []
    current = ''
    for word in words:
        if current and len(current) + len(word) + 1 > width:
            lines.append(current)
            current = word
        else:
            current = f'{current} {word}'.strip()
    if current:
        lines.append(current)
    return lines or ['']


def _pdf_document(pages):
    objects = [None, None]
    page_ids = []

    def add_object(value):
        objects.append(value)
        return len(objects) - 1

    font_regular = add_object(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>')
    font_bold = add_object(b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>')

    for page_number, page_lines in enumerate(pages):
        commands = ['BT']
        y = 790
        for index, line in enumerate(page_lines):
            is_document_title = page_number == 0 and index == 0
            font = 'F2' if is_document_title else 'F1'
            size = 19 if is_document_title else 10
            commands.append(f'/{font} {size} Tf 1 0 0 1 48 {y} Tm ({_pdf_text(line)}) Tj')
            y -= 17 if index == 0 else 15
        commands.append('ET')
        stream = '\n'.join(commands).encode('cp1252', errors='replace')
        stream_id = add_object(
            b'<< /Length ' + str(len(stream)).encode('ascii') + b' >>\nstream\n' + stream + b'\nendstream'
        )
        page_id = add_object(
            f'<< /Type /Page /Parent 1 0 R /MediaBox [0 0 595 842] '
            f'/Resources << /Font << /F1 {font_regular} 0 R /F2 {font_bold} 0 R >> >> '
            f'/Contents {stream_id} 0 R >>'.encode('ascii')
        )
        page_ids.append(page_id)

    objects[0] = b''
    objects[1] = (
        b'<< /Type /Pages /Kids ['
        + b' '.join(f'{page_id} 0 R'.encode('ascii') for page_id in page_ids)
        + b'] /Count '
        + str(len(page_ids)).encode('ascii')
        + b' >>'
    )
    catalog_id = add_object(b'<< /Type /Catalog /Pages 1 0 R >>')

    output = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for object_id in range(1, len(objects)):
        offsets.append(len(output))
        output.extend(f'{object_id} 0 obj\n'.encode('ascii'))
        output.extend(objects[object_id])
        output.extend(b'\nendobj\n')

    xref_offset = len(output)
    output.extend(f'xref\n0 {len(objects)}\n'.encode('ascii'))
    output.extend(b'0000000000 65535 f \n')
    for offset in offsets[1:]:
        output.extend(f'{offset:010d} 00000 n \n'.encode('ascii'))
    output.extend(
        f'trailer\n<< /Size {len(objects)} /Root {catalog_id} 0 R >>\n'
        f'startxref\n{xref_offset}\n%%EOF'.encode('ascii')
    )
    return bytes(output)


def build_payment_invoice(order, payment):
    paid_at = timezone.localtime(payment.paid_at) if payment.paid_at else None
    is_test_payment = payment.status == payment.Status.TEST_PAID
    lines = [
        'MALVINO LUXE - TESTE' if is_test_payment else 'MALVINO LUXE',
        'FACTURA DE COMPRA - SEM VALOR FISCAL' if is_test_payment else 'FACTURA DE COMPRA',
    ]
    if is_test_payment:
        lines.extend([
            'PAGAMENTO SIMULADO - NENHUM VALOR FOI TRANSFERIDO',
            '',
        ])
    lines.extend([
        f'Factura: FAT-{payment.reference}',
        f'Encomenda: {order.order_number}',
        f'Data de pagamento: {paid_at.strftime("%d/%m/%Y %H:%M") if paid_at else "-"}',
        '',
        *_wrap(f'Cliente: {order.customer.name}'),
        *_wrap(f'Email: {order.customer.user.email}'),
        *_wrap(f'Contacto: {order.customer.contact}'),
        '',
        'ARTIGOS',
        '--------------------------------------------------------------------------',
    ])

    for item in order.items.all():
        description = (
            f'{item.product_name} x {item.quantity}  '
            f'{item.unit_price:.2f} {order.currency}/un.  {item.line_total:.2f} {order.currency}'
        )
        lines.extend(_wrap(description))

    lines.extend([
        '--------------------------------------------------------------------------',
        f'Subtotal: {order.subtotal:.2f} {order.currency}',
        f'Entrega: {order.delivery_fee:.2f} {order.currency}',
        f'TOTAL PAGO: {payment.amount:.2f} {payment.currency}',
        '',
        f'Metodo: {payment.get_method_display()}',
        f'Referencia do pagamento: {payment.reference}',
        'Pagamento de teste simulado; nenhuma transferencia real foi feita.' if is_test_payment else 'Pagamento confirmado.',
        '',
        'Obrigado por escolher a Malvino Luxe.',
    ])

    max_lines = 44
    pages = [lines[index:index + max_lines] for index in range(0, len(lines), max_lines)]
    return _pdf_document(pages or [['MALVINO LUXE', 'RECIBO DE PAGAMENTO']])
