select * from {{ ref('stg_orders') }} where amount < 0 or amount > 5000
