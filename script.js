
const url = "https://www.linkedin.com/jobs/view/4496363036/";

async function test() {
    try {
        const response = await fetch(url, {
            method: "GET",
            redirect: "follow",
            headers: {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9"
            }
        });

        const html = await response.text();

        console.log("Status:", response.status);
        console.log("Final URL:", response.url);
        console.log("HTML Length:", html.length);
        console.log("Content Type:", response.headers.get("content-type"));

        console.log("\n--- HTML PREVIEW ---\n");
        console.log(html.substring(0, 5000));

        console.log("\n--- SEARCH CHECK ---");
        console.log("IDR found:", html.includes("IDR"));
        console.log("Senior DBA found:", html.includes("Senior DBA"));
        console.log("Remote opportunity found:", html.includes("remote opportunity"));

        require("fs").writeFileSync("linkedin_raw.html", html);

        console.log("\nSaved: linkedin_raw.html");

    } catch (error) {
        console.error("Request failed:", error.message);
    }
}

test();
