# Build and test with the SDK image, run on the smaller ASP.NET runtime image.
# Build from the repository root so the tests can read the committed sample ledger:
#   docker build -f dotnet/Dockerfile -t rail-risk-dotnet .
# Run with a ledger directory mounted read-only:
#   docker run --rm -p 8080:8080 -v "$PWD/data/sample/state_oot:/state:ro" rail-risk-dotnet

FROM mcr.microsoft.com/dotnet/sdk:10.0.404@sha256:8c6edfb26c85153f236d26efebd9ad349aec403583f343f201ee67838b23658d AS build
WORKDIR /src
COPY dotnet/global.json dotnet/RailRisk.sln dotnet/
COPY dotnet/src/RailRisk.Api/RailRisk.Api.csproj dotnet/src/RailRisk.Api/
COPY dotnet/tests/RailRisk.Tests/RailRisk.Tests.csproj dotnet/tests/RailRisk.Tests/
RUN dotnet restore dotnet/RailRisk.sln
COPY dotnet/ dotnet/
COPY data/sample/state_oot/state.sqlite data/sample/state_oot/state.sqlite
COPY reports/serving/guard_v2.json reports/serving/guard_v2.json
RUN dotnet build dotnet/RailRisk.sln --no-restore -c Release
RUN dotnet test dotnet/RailRisk.sln --no-build -c Release
RUN dotnet publish dotnet/src/RailRisk.Api/RailRisk.Api.csproj --no-build -c Release -o /out

FROM mcr.microsoft.com/dotnet/aspnet:10.0.15@sha256:aac50ceef10391e78a899e3d2ccd00bbafa2dcb56ccf4586cbccf00edb84fc21 AS run
WORKDIR /app
COPY --from=build /out/ ./
COPY --from=build /src/reports/serving/guard_v2.json /app/guard_v2.json
ENV ASPNETCORE_HTTP_PORTS=8080 \
    RAIL_SERVE_STATE=/state \
    RAIL_GUARD=/app/guard_v2.json
EXPOSE 8080
USER $APP_UID
ENTRYPOINT ["dotnet", "RailRisk.Api.dll"]
