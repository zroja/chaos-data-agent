select max(order_date) as newest
from {{ ref('stg_orders') }}
having max(order_date) < cast('{{ var("as_of") }}' as date) - interval 2 day
