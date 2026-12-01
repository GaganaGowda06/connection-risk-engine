namespace RailRisk.Api.Http;

/// <summary>An error the handlers turn into a status code and a {"detail": ...} body.</summary>
public sealed class ApiError(int status, object detail) : Exception(detail.ToString())
{
    public int Status { get; } = status;

    public object Detail { get; } = detail;
}
