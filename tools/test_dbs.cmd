@echo off
rem Testovacie databázy pre pytest (tests\dbs.py): PostgreSQL 17 na 55432, SQL Server 2022 na 51433.
rem Kontajnery ostávajú bežať; testy si databázu stowmesh_test zakaždým založia nanovo.
docker start stowmesh-pg >NUL 2>&1 || docker run -d --name stowmesh-pg -e POSTGRES_PASSWORD=stowmesh -p 127.0.0.1:55432:5432 postgres:17-alpine
docker start stowmesh-mssql >NUL 2>&1 || docker run -d --name stowmesh-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD=Stowmesh_Test_2026 -e MSSQL_PID=Developer -p 127.0.0.1:51433:1433 mcr.microsoft.com/mssql/server:2022-latest
