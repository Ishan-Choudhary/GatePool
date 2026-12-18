const COGNITO_ENDPOINT = "https://cognito-idp.ap-south-1.amazonaws.com/";
const CLIENT_ID = "ja3nhlt8dug8893kvs4vcqve1";

async function cognitoRequest(action, payload) {
  const res = await fetch(COGNITO_ENDPOINT, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-amz-json-1.1",
      "X-Amz-Target": `AWSCognitoIdentityProviderService.${action}`
    },
    body: JSON.stringify(payload)
  });

  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.message || data.__type || `Cognito ${action} failed (${res.status})`);
  }
  return data;
}

export function signUpUser(email, password) {
  return cognitoRequest("SignUp", {
    ClientId: CLIENT_ID,
    Username: email,
    Password: password,
    UserAttributes: [{ Name: "email", Value: email }]
  });
}

export function confirmSignUp(email, code) {
  return cognitoRequest("ConfirmSignUp", {
    ClientId: CLIENT_ID,
    Username: email,
    ConfirmationCode: code
  });
}

export function resendCode(email) {
  return cognitoRequest("ResendConfirmationCode", {
    ClientId: CLIENT_ID,
    Username: email
  });
}

export async function loginUser(email, password) {
  const data = await cognitoRequest("InitiateAuth", {
    ClientId: CLIENT_ID,
    AuthFlow: "USER_PASSWORD_AUTH",
    AuthParameters: {
      USERNAME: email,
      PASSWORD: password
    }
  });

  const idToken = data?.AuthenticationResult?.IdToken;
  if (!idToken) {
    throw new Error("Cognito login did not return an IdToken");
  }

  localStorage.setItem("gatepool_token", idToken);
  return idToken;
}
