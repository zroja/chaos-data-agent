select * from read_parquet('{{ env_var("LAKEHOUSE_DIR", "lakehouse/healthy") }}/orders/*/*.parquet', hive_partitioning = true)
